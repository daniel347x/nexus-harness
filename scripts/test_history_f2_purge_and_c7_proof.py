"""Isolated per-engine C7 proof suite for simplified Design F2 (§3.9.1-§3.9.9).

Every test runs strictly inside pytest's tmp_path (isolated HOME, CLAUDE_CONFIG_DIR,
OC_ENGINE_DIR, History settings, synthetic /proc, cgroup root, boot_id, and loopback
OpenCode HTTP server) with real SQLite Store/Room/Mail/X6/X12 and real Linux
F_OFD_SETLK/F_OFD_GETLK locks. Zero live stores, sockets, mail, or Workflowy nodes
are ever touched.
"""
from __future__ import annotations

import copy
from dataclasses import asdict, replace
import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
import threading
import io
import urllib.parse

import pytest

import history_trim as trim
import oc_client
import oc_history as history
import oc_history_settings


CREATED_MS = 1790856000000  # 2026-10-01T12:00:00Z -> period 2026-10
BOOT_1 = '11111111-1111-4111-8111-111111111111'
BOOT_2 = '22222222-2222-4222-8222-222222222222'


def _uuid(n: int) -> str:
    return f'{n:08x}-2222-4333-8444-555555555555'


def _dir_bytes(root: Path) -> int:
    if not root.exists():
        return 0
    total = 0
    for dirpath, _, filenames in os.walk(root, followlinks=False):
        for fname in filenames:
            p = Path(dirpath) / fname
            if not p.is_symlink():
                total += p.stat().st_size
    return total


def _write_jsonl(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = ''.join(json.dumps(rec, ensure_ascii=True, separators=(',', ':')) + '\n' for rec in records)
    path.write_text(body, encoding='utf-8')
    return path


def _claude_records(text: str = 'Hello Claude', reply: str = 'Hello Dan') -> list[dict]:
    return [
        {
            'type': 'user',
            'uuid': 'u-1',
            'timestamp': '2026-10-01T12:00:00Z',
            'message': {'role': 'user', 'content': text},
        },
        {
            'type': 'assistant',
            'uuid': 'a-1',
            'timestamp': '2026-10-01T12:00:05Z',
            'message': {
                'id': 'msg-1',
                'role': 'assistant',
                'model': 'claude-opus-4-6',
                'content': [{'type': 'text', 'text': reply}],
            },
        },
    ]


def _neon_records(turn1: str = 'Neon prompt 1', reply1: str = 'Neon reply 1') -> list[dict]:
    return [
        {
            'step_index': 1,
            'type': 'USER_INPUT',
            'source': 'USER_EXPLICIT',
            'created_at': '2026-10-01T12:00:00Z',
            'content': turn1,
        },
        {
            'step_index': 2,
            'type': 'PLANNER_RESPONSE',
            'source': 'MODEL',
            'created_at': '2026-10-01T12:00:05Z',
            'content': reply1,
            'status': 'DONE',
        },
    ]


def _proc_stat_line(pid: int, state: str = 'S', start_ticks: int = 424242, comm: str = 'claude') -> str:
    middle = ' '.join(['0'] * 18)
    return f'{pid} ({comm}) {state} {middle} {start_ticks} 0\n'


class _EmptyOpenCode:
    """Offline test-named double returning zero OpenCode sessions (never touches live port 4096)."""

    def oc_sessions(self):
        return []

    def oc_session(self, sid):
        raise oc_client.OpenCodeError(404, 'NotFound', f'offline test double: {sid}')

    def oc_messages(self, sid):
        raise oc_client.OpenCodeError(404, 'NotFound', f'offline test double: {sid}')

    def oc_children(self, sid):
        return []

    def oc_status(self):
        return True, {}

    def oc_inbox(self, sid):
        return []

    def oc_get(self, path):
        return []


class _FakeHost:
    def __init__(self, state_root: Path):
        self.state_root = Path(state_root)
        self.calls: list[tuple[str, dict]] = []

    def call(self, method: str, **kwargs):
        self.calls.append((method, kwargs))
        assert method == 'health'
        return {'state_root': str(self.state_root)}


class _IsolatedEnv:
    """Per-test isolated filesystem, cgroup, /proc, boot_id, Store, Room, and History archive."""

    def __init__(self, tmp_path: Path, monkeypatch):
        self.root = tmp_path
        self.home = tmp_path / 'home'
        self.claude_dir = self.home / '.claude'
        self.claude_projects = self.claude_dir / 'projects'
        self.claude_sessions_dir = self.claude_dir / 'sessions'
        self.agy_root = self.home / '.gemini' / 'antigravity-cli'
        self.host_state = tmp_path / 'host-state'
        self.proc_root = tmp_path / 'proc'
        self.tmp_root = tmp_path / 'tmp'
        self.cgroup_root = tmp_path / 'cgroup'
        self.boot_id_path = self.proc_root / 'sys' / 'kernel' / 'random' / 'boot_id'
        self.self_cgroup = tmp_path / 'self-cgroup'
        self.self_ns_link = tmp_path / 'self-cgroup-ns'

        for d in (
            self.claude_projects,
            self.claude_sessions_dir,
            self.agy_root / 'conversations',
            self.agy_root / 'brain',
            self.agy_root / 'annotations',
            self.host_state,
            self.proc_root,
            self.tmp_root,
            self.cgroup_root / 'engine-room.slice',
        ):
            d.mkdir(parents=True, exist_ok=True)
        self.set_boot_id(BOOT_1)
        self.set_attested_unit('oc-history-sweep.service')

        monkeypatch.setenv('HOME', str(self.home))
        monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(self.claude_dir))
        monkeypatch.setattr(trim, 'ANTIGRAVITY_ROOT', self.agy_root)
        # Never allow any test to contact the live OpenCode server on 127.0.0.1:4096.
        monkeypatch.setattr('transport_routes.opencode_base', lambda *, path=None: 'http://127.0.0.1:1')
        monkeypatch.setattr(oc_client, 'auth_header', lambda password=None: 'Basic b2ZmbGluZTp0ZXN0')

        from engine import identity
        from engine.state import process as state_process

        monkeypatch.setattr(state_process, 'PROC', self.proc_root)
        monkeypatch.setattr(state_process, 'BOOT_ID_PATH', self.boot_id_path)
        monkeypatch.setattr(identity, 'DEFAULT_CGROUP_FILE', self.self_cgroup)
        monkeypatch.setattr(identity, 'DEFAULT_NS_LINK', self.self_ns_link)

        from engine.mark import schema as mark_schema
        from engine.purge import ensure as ensure_purge
        from engine.room import Room
        from engine.state import schema as state_schema
        from engine.store import Store

        self.store = Store.open(create=True)
        state_schema.ensure(self.store)
        mark_schema.ensure(self.store)
        ensure_purge(self.store)
        from engine.login import schema as login_schema
        from engine.supervision import schema as supervision_schema
        supervision_schema.ensure(self.store)
        login_schema.ensure(self.store)
        self.room = Room.over(self.store)
        self.settings = replace(oc_history_settings.load(), retention_days=1)
        private_settings = asdict(self.settings)
        for name, leaf in (
            ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'),
            ('originals_dir', 'originals'), ('library_dir', 'library'),
            ('lock_dir', 'locks'), ('measure_dir', 'measure'),
        ):
            private_settings[name] = str(tmp_path / leaf)
        settings_path = tmp_path / 'session-history.json'
        settings_path.write_text(json.dumps(private_settings), encoding='utf-8')
        monkeypatch.setattr(oc_history_settings, 'CONFIG_PATH', settings_path)
        self.settings = oc_history_settings.load()
        self.con = history.open_archive(self.settings.archive_path)

        # Open caller session for I-3 attested explicit CLI / restore calls.
        self.caller_id = 'ses_attested_operator'
        with self.store.write('state') as tx:
            tx.execute(
                'INSERT INTO sessions '
                '(id, engine, role, generation, holds_seat, covered_seq, started_at, close_on_done, seat, live_state) '
                "VALUES (?, 'opencode', 'manager', 1, 1, 0, 100.0, 0, 'role:primary', 'running')",
                (self.caller_id,),
            )

    def close(self) -> None:
        self.con.close()
        self.store.close()

    def set_boot_id(self, boot_id: str) -> None:
        self.boot_id_path.parent.mkdir(parents=True, exist_ok=True)
        self.boot_id_path.write_text(boot_id + '\n', encoding='utf-8')

    def set_attested_unit(self, unit_name: str | None) -> None:
        if self.self_ns_link.exists() or self.self_ns_link.is_symlink():
            self.self_ns_link.unlink()
        if unit_name is None:
            self.self_cgroup.write_text('0::/user.slice/user-1000.slice\n', encoding='utf-8')
            os.symlink('cgroup:[9999999999]', self.self_ns_link)
        else:
            self.self_cgroup.write_text(f'0::/system.slice/{unit_name}\n', encoding='utf-8')
            os.symlink('cgroup:[4026531835]', self.self_ns_link)

    def set_cutover(self, boot_id: str) -> None:
        with self.store.write('state') as tx:
            tx.execute(
                'INSERT INTO cutover (id, boot_id, recorded_at) '
                'VALUES (1, ?, 100.0) '
                'ON CONFLICT(id) DO UPDATE SET boot_id=excluded.boot_id',
                (boot_id,),
            )

    def set_scope_populated(self, run_scope: str, populated: int | None) -> Path:
        scope_dir = self.cgroup_root / run_scope.lstrip('/')
        scope_dir.parent.mkdir(parents=True, exist_ok=True)
        if populated is None:
            if scope_dir.exists():
                for child in list(scope_dir.iterdir()):
                    child.unlink()
                scope_dir.rmdir()
        else:
            scope_dir.mkdir(parents=True, exist_ok=True)
            (scope_dir / 'cgroup.events').write_text(f'populated {populated}\nfrozen 0\n', encoding='utf-8')
        return scope_dir

    def insert_session(
        self,
        sid: str,
        *,
        engine: str,
        program_kind: str | None = 'freestanding',
        program: str | None = None,
        engine_session_id: str | None = None,
        transcript_path: str | None = None,
        run_dir: str | None = None,
        run_scope: str | None = None,
        generation: int = 1,
        drained_generation: int | None = 1,
        pid: int | None = 999991,
        pid_start: int | None = 12345,
        boot_id: str | None = BOOT_1,
        close_requested_at: float | None = None,
        stop_kind: str | None = 'done',
    ) -> None:
        with self.store.write('state') as tx:
            tx.execute(
                'INSERT INTO sessions ('
                'id, engine, role, generation, holds_seat, covered_seq, started_at, '
                'close_requested_at, program_kind, program, engine_session_id, transcript_path, '
                'run_dir, run_scope, drained_generation, pid, pid_start, boot_id, stop_kind, close_on_done'
                ') VALUES (?, ?, ?, ?, 0, 0, 100.0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)',
                (
                    sid,
                    engine,
                    'worker',
                    generation,
                    close_requested_at,
                    program_kind,
                    program,
                    engine_session_id,
                    transcript_path,
                    run_dir,
                    run_scope,
                    drained_generation,
                    pid,
                    pid_start,
                    boot_id,
                    stop_kind,
                ),
            )
            tx.execute(
                "UPDATE sessions SET live_state=?, last_activity_at=100.0, "
                "close_requested_at=NULL, close_requested_by=NULL WHERE id=?",
                ('stopped' if close_requested_at is not None else 'running', sid),
            )

    def close_via_x6(self, sid: str, *, now: float = 200.0) -> None:
        from engine import state as engine_state
        from engine.state import sessions as state_sessions

        with self.store.write(engine_state.park_write_modules()) as tx:
            state_sessions.mark_stopped(
                tx, session=sid, cause='act', by=self.caller_id,
                env={'OPENCODE_SESSION_ID': self.caller_id}, now=now,
            )
        # Fixture for the existing pending-purge scenarios. Production now
        # schedules this row in History Step 0, not in the stop hook.
        with self.store.write('purge') as tx:
            row = tx.execute("SELECT engine, engine_session_id FROM sessions WHERE id=?", (sid,)).fetchone()
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count) "
                "VALUES (?, ?, ?, 'pending', 0) ON CONFLICT(target) DO NOTHING",
                (sid, row['engine'], row['engine_session_id']),
            )

    def mark_notice(self, key: str, state: str, *, returned_why: str | None = None) -> None:
        with self.store.write('state') as tx:
            if state == 'passed':
                tx.execute(
                    "UPDATE messages SET state='passed', passed_at=300.0 WHERE key=?",
                    (key,),
                )
            elif state == 'returned':
                tx.execute(
                    "UPDATE messages SET state='returned', marked_at=300.0, returned_why=? WHERE key=?",
                    (returned_why or 'dropped', key),
                )
            else:
                tx.execute('UPDATE messages SET state=? WHERE key=?', (state, key))

    def create_neon_native(
        self,
        cid: str,
        *,
        parent_cid: str | None = None,
        records: list[dict] | None = None,
    ) -> dict[str, Path]:
        idx = self.agy_root / 'conversation_summaries.db'
        con = sqlite3.connect(str(idx))
        try:
            con.execute(
                'CREATE TABLE IF NOT EXISTS conversation_summaries ('
                'conversation_id TEXT PRIMARY KEY, parent_conversation_id TEXT)'
            )
            con.execute(
                'INSERT OR REPLACE INTO conversation_summaries (conversation_id, parent_conversation_id) '
                'VALUES (?, ?)',
                (cid, parent_cid),
            )
            con.commit()
        finally:
            con.close()

        db_path = self.agy_root / 'conversations' / f'{cid}.db'
        db_con = sqlite3.connect(str(db_path))
        try:
            db_con.execute('CREATE TABLE IF NOT EXISTS steps (id INTEGER PRIMARY KEY, body TEXT)')
            db_con.execute("INSERT INTO steps (body) VALUES ('" + ('x' * 4096) + "')")
            db_con.commit()
        finally:
            db_con.close()
        wal = self.agy_root / 'conversations' / f'{cid}.db-wal'
        shm = self.agy_root / 'conversations' / f'{cid}.db-shm'
        wal.write_bytes(b'wal-bytes-' * 64)
        shm.write_bytes(b'shm-bytes-' * 64)

        ann = self.agy_root / 'annotations' / f'{cid}.pbtxt'
        ann.write_text(f'conversation_id: "{cid}"\n', encoding='utf-8')

        brain_dir = self.agy_root / 'brain' / cid
        tpath = brain_dir / '.system_generated' / 'logs' / 'transcript_full.jsonl'
        _write_jsonl(tpath, _neon_records() if records is None else records)
        return {'db': db_path, 'wal': wal, 'shm': shm, 'ann': ann, 'brain': brain_dir, 'transcript': tpath}

    def add_fake_proc(
        self,
        pid: int,
        *,
        start_ticks: int = 77777,
        cmdline: list[str] = ('/usr/bin/node',),
        fds: dict[str, str] | None = None,
        claude_session_record: dict | None = None,
    ) -> Path:
        pdir = self.proc_root / str(pid)
        (pdir / 'fd').mkdir(parents=True, exist_ok=True)
        (pdir / 'stat').write_text(_proc_stat_line(pid, 'S', start_ticks), encoding='utf-8')
        (pdir / 'cmdline').write_bytes(b'\x00'.join(a.encode('utf-8') for a in cmdline) + b'\x00')
        for fd_num, target in (fds or {}).items():
            link = pdir / 'fd' / str(fd_num)
            if link.exists() or link.is_symlink():
                link.unlink()
            os.symlink(target, link)
        if claude_session_record is not None:
            rec_path = self.claude_sessions_dir / f'{pid}.json'
            rec_path.write_text(json.dumps(claude_session_record), encoding='utf-8')
        return pdir

    def remove_fake_proc(self, pid: int) -> None:
        pdir = self.proc_root / str(pid)
        if pdir.exists():
            trim._safe_unlink_path(str(pdir))
        rec_path = self.claude_sessions_dir / f'{pid}.json'
        rec_path.unlink(missing_ok=True)

    def sweep_kwargs(self, **extra) -> dict:
        base = dict(
            con=self.con,
            settings=self.settings,
            sources=history.Sources(projects=self.claude_projects, opencode=_EmptyOpenCode(), room=self.room),
            room=self.room,
            store=self.store,
            antigravity_root=self.agy_root,
            proc_root=self.proc_root,
            claude_sessions_dir=self.claude_sessions_dir,
            tmp_root=self.tmp_root,
            boot_id_path=self.boot_id_path,
            cgroup_root=self.cgroup_root,
            env={},
        )
        base.update(extra)
        return base


class _LocalOpenCodeServer:
    """Real loopback HTTP server implementing OpenCode's exact API over a tmp_path folder."""

    def __init__(self, store_dir: Path):
        self.store_dir = Path(store_dir)
        self.store_dir.mkdir(parents=True, exist_ok=True)
        self.active: dict[str, dict] = {}
        self.inboxes: dict[str, list[dict]] = {}
        self.jobs: dict[str, list[dict]] = {}
        self.delete_log: list[str] = []
        self.import_log: list[str] = []
        self.on_before_recheck = None
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def _session_file(self, sid: str) -> Path:
        return self.store_dir / f'{sid}.json'

    def put_session(self, info: dict, messages: list[dict]) -> Path:
        with self._lock:
            p = self._session_file(info['id'])
            p.write_text(json.dumps({'info': info, 'messages': messages}), encoding='utf-8')
            return p

    def get_session_record(self, sid: str) -> dict | None:
        p = self._session_file(sid)
        if not p.is_file():
            return None
        return json.loads(p.read_text(encoding='utf-8'))

    def all_records(self) -> list[dict]:
        return [json.loads(p.read_text(encoding='utf-8')) for p in sorted(self.store_dir.glob('*.json'))]

    def start(self, monkeypatch) -> str:
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _send_json(self, code: int, payload) -> None:
                raw = json.dumps(payload).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query)
                with srv._lock:
                    if path == '/api/session/active':
                        if srv.on_before_recheck is not None:
                            cb = srv.on_before_recheck
                            cb()
                        self._send_json(200, {'data': dict(srv.active)})
                        return
                    if path == '/api/experimental/job':
                        root_id = (qs.get('sessionID') or [''])[0]
                        self._send_json(200, {'data': list(srv.jobs.get(root_id, []))})
                        return
                    if path == '/api/session':
                        parent_filter = (qs.get('parentID') or [None])[0]
                        infos = [r['info'] for r in srv.all_records()]
                        if parent_filter is not None:
                            infos = [i for i in infos if i.get('parentID') == parent_filter]
                        self._send_json(200, {'data': infos})
                        return
                    if path.startswith('/api/session/'):
                        rest = path[len('/api/session/'):].split('/')
                        sid = rest[0]
                        rec = srv.get_session_record(sid)
                        if len(rest) == 2 and rest[1] == 'inbox':
                            self._send_json(200, {'data': list(srv.inboxes.get(sid, []))})
                            return
                        if rec is None:
                            self._send_json(404, {'_tag': 'NotFound', 'message': f'missing {sid}'})
                            return
                        if len(rest) == 1:
                            self._send_json(200, {'data': rec['info']})
                            return
                        if len(rest) == 2 and rest[1] == 'message':
                            self._send_json(200, {'data': rec['messages']})
                            return
                self._send_json(404, {'_tag': 'NotFound', 'message': path})

            def do_DELETE(self):
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path.startswith('/api/session/'):
                    sid = parsed.path[len('/api/session/'):]
                    with srv._lock:
                        srv.delete_log.append(sid)
                        p = srv._session_file(sid)
                        if not p.is_file():
                            self._send_json(404, {'_tag': 'NotFound', 'message': f'missing {sid}'})
                            return
                        p.unlink()
                        self._send_json(200, {'data': {'deleted': sid}})
                        return
                self._send_json(404, {'_tag': 'NotFound', 'message': parsed.path})

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length).decode('utf-8')) if length else {}
                if self.path == '/api/experimental/session/import':
                    info = copy.deepcopy(body['info'])
                    messages = copy.deepcopy(body['messages'])
                    sid = info['id']
                    with srv._lock:
                        srv.import_log.append(sid)
                        p = srv._session_file(sid)
                        if p.is_file():
                            self._send_json(409, {'error': 'already exists'})
                            return
                        p.write_text(json.dumps({'info': info, 'messages': messages}), encoding='utf-8')
                        self._send_json(200, {'data': {'imported': sid}})
                        return
                self._send_json(404, {'_tag': 'NotFound', 'message': self.path})

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        port = self._server.server_address[1]
        base = f'http://127.0.0.1:{port}'
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        monkeypatch.setattr('transport_routes.opencode_base', lambda *, path=None: base)
        monkeypatch.setattr(oc_client, 'auth_header', lambda password=None: 'Basic dGVzdDp0ZXN0')
        return base

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


@pytest.fixture
def env(tmp_path, monkeypatch):
    iso = _IsolatedEnv(tmp_path, monkeypatch)
    try:
        yield iso
    finally:
        iso.close()


# ------------------------------------------------------------------ 1. Claude round-trip & edge cases


def test_claude_c7_round_trip_plan_notice_archive_delete_shrink_restore_and_repurge(env):
    native = _uuid(101)
    sid = 'cc-' + native
    slug_dir = env.claude_projects / 'proj-alpha'
    tpath = _write_jsonl(slug_dir / f'{native}.jsonl', _claude_records())
    sub_path = _write_jsonl(slug_dir / native / 'subagents' / 'agent-sub1.jsonl', _claude_records('Sub task', 'Sub ok'))
    tool_out = slug_dir / native / 'tool-results' / 'out.txt'
    tool_out.parent.mkdir(parents=True, exist_ok=True)
    tool_out.write_text('tool output payload ' * 128, encoding='utf-8')
    run_dir = env.host_state / native
    prompt_file = run_dir / 'g000001' / 'prompt.md'
    prompt_file.parent.mkdir(parents=True, exist_ok=True)
    prompt_file.write_text('launch prompt bytes ' * 64, encoding='utf-8')

    orig_t_bytes = tpath.read_bytes()
    orig_sub_bytes = sub_path.read_bytes()
    orig_tool_bytes = tool_out.read_bytes()
    orig_prompt_bytes = prompt_file.read_bytes()

    env.insert_session(
        sid,
        engine='claude',
        transcript_path=str(tpath),
        run_dir=str(run_dir),
        generation=1,
        drained_generation=1,
        boot_id=BOOT_1,
    )
    # Close through real core X6 -> atomically creates purges.pending.
    env.close_via_x6(sid)
    assert env.room.purge(sid)['data']['state'] == 'pending'

    bytes_before = _dir_bytes(env.claude_projects) + _dir_bytes(env.host_state)
    assert bytes_before > 0

    # Sweep 1 (Step 3): plan + content-keyed Mail.send notice to role:inbox in ONE ('purge','state') tx.
    sw1 = trim.sweep_purges(**env.sweep_kwargs())
    assert len(sw1['planned']) == 1 and sw1['planned'][0]['target'] == sid
    assert sw1['planned'][0]['plan_count'] == 1
    expected_key = trim._plan_notice_key([(sid, 0)])
    assert sw1['notice_key'] == expected_key
    prow = env.room.purge(sid)['data']
    assert prow['state'] == 'planned' and prow['plan_count'] == 1 and prow['plan_notice_key'] == expected_key
    msg = env.room.message_by_key(expected_key)['data']
    assert msg['sender'] == 'job:oc-history-sweep'
    assert msg['to'] == 'role:inbox'
    assert msg['kind'] == 'notice'
    assert msg['state'] == 'waiting'
    assert sid in msg['body']

    # Sweep 2 while notice is still 'waiting': stays planned, held plan_notice_not_yet_delivered, zero delete.
    sw2 = trim.sweep_purges(**env.sweep_kwargs())
    assert sw2['purged'] == [] and sw2['withdrawn'] == [] and sw2['planned'] == []
    assert (sid, 'plan_notice_not_yet_delivered') in sw2['held']
    assert env.room.purge(sid)['data']['state'] == 'planned'
    assert env.room.purge(sid)['data']['plan_count'] == 1
    assert tpath.exists()

    # Notice delivered ('passed') -> Sweep 3 archives verified .tar.gz, unlinks all members, commits purged.
    env.mark_notice(expected_key, 'passed')
    preview = trim.trim_one(sid, dry_run=True, print_report=False, **env.sweep_kwargs())['purge']
    assert preview['ok'] is True
    assert 'publish_original' in {a['action'] for a in preview['required_actions']}
    assert env.room.purge(sid)['data']['state'] == 'planned'
    assert not Path(env.settings.originals_dir).exists()
    assert tpath.read_bytes() == orig_t_bytes and prompt_file.read_bytes() == orig_prompt_bytes
    sw3 = trim.sweep_purges(**env.sweep_kwargs())
    assert len(sw3['purged']) == 1 and sw3['purged'][0]['target'] == sid
    prow_purged = env.room.purge(sid)['data']
    assert prow_purged['state'] == 'purged'
    assert prow_purged['archive_path'] and Path(prow_purged['archive_path']).is_file()
    assert prow_purged['archive_sha256'] == hashlib.sha256(Path(prow_purged['archive_path']).read_bytes()).hexdigest()
    assert not tpath.exists() and not (slug_dir / native).exists() and not run_dir.exists()
    bytes_after = _dir_bytes(env.claude_projects) + _dir_bytes(env.host_state)
    assert bytes_after < bytes_before and bytes_after == 0

    # Restore via I-3 attested caller -> files restored identically, purges.state -> restored.
    host = _FakeHost(env.host_state)
    restored = trim.restore_purged(
        sid,
        con=env.con,
        settings=env.settings,
        sources=history.Sources(projects=env.claude_projects, room=env.room),
        host=host,
        room=env.room,
        store=env.store,
        env={'OPENCODE_SESSION_ID': env.caller_id},
        require_caller=True,
    )
    assert restored['conversations'][0]['outcome'] == 'restored'
    assert restored['purges_restored'] == [sid]
    prow_restored = env.room.purge(sid)['data']
    assert prow_restored['state'] == 'restored'
    assert prow_restored['restored_by'] == env.caller_id
    assert prow_restored['restored_at'] is not None
    assert tpath.read_bytes() == orig_t_bytes
    assert sub_path.read_bytes() == orig_sub_bytes
    assert tool_out.read_bytes() == orig_tool_bytes
    assert prompt_file.read_bytes() == orig_prompt_bytes

    # Automatic sweep never touches a restored row.
    sw_after_restore = trim.sweep_purges(**env.sweep_kwargs())
    assert sw_after_restore['planned'] == [] and sw_after_restore['purged'] == []
    assert env.room.purge(sid)['data']['state'] == 'restored'

    # Explicit purge_one purges restored -> purged again.
    repurged = trim.purge_one(
        sid,
        **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}),
        require_caller=True,
    )
    assert repurged['ok'] is True and repurged['outcome'] == 'purged'
    assert env.room.purge(sid)['data']['state'] == 'purged'
    assert not tpath.exists() and not run_dir.exists()


def test_claude_in_use_holds_modified_file_hold_cas_loser_and_carried_paths(env):
    native = _uuid(102)
    sid = 'cc-' + native
    slug_dir = env.claude_projects / 'proj-beta'
    tpath = _write_jsonl(slug_dir / f'{native}.jsonl', _claude_records())
    run_dir = env.host_state / native
    (run_dir / 'g000001').mkdir(parents=True, exist_ok=True)
    (run_dir / 'g000001' / 'prompt.md').write_text('prompt', encoding='utf-8')

    env.insert_session(sid, engine='claude', transcript_path=str(tpath), run_dir=str(run_dir))
    env.close_via_x6(sid)

    # 1. Live ~/.claude/sessions/<pid>.json hold
    env.add_fake_proc(
        5001,
        start_ticks=88001,
        cmdline=['/usr/bin/node', 'claude'],
        claude_session_record={'pid': 5001, 'procStart': 88001, 'bootId': BOOT_1, 'sessionId': native},
    )
    res_rec = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_rec['ok'] is False and res_rec['reason'].startswith('claude_session_record_live:pid=5001')
    env.remove_fake_proc(5001)

    # 2. Live /proc/<pid>/cmdline hold (hand-run claude --resume <uuid>)
    env.add_fake_proc(5002, start_ticks=88002, cmdline=['claude', '--resume', native])
    res_cmd = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_cmd['ok'] is False and res_cmd['reason'].startswith('claude_cmdline_live:pid=5002')
    env.remove_fake_proc(5002)

    # 3. Live /tmp/claude-<uid>/.../<uuid>/tasks fd hold
    tasks_target = env.tmp_root / f'claude-{os.getuid()}' / 'proj-beta' / native / 'tasks' / 't1'
    env.add_fake_proc(5003, start_ticks=88003, fds={'3': str(tasks_target)})
    res_tasks = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_tasks['ok'] is False and res_tasks['reason'].startswith('claude_tasks_fd_live:pid=5003')
    env.remove_fake_proc(5003)

    # 4. Live run_dir fd hold
    env.add_fake_proc(5004, start_ticks=88004, fds={'4': str(run_dir / 'g000001' / 'prompt.md')})
    res_rd = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_rd['ok'] is False and res_rd['reason'].startswith('claude_rundir_fd_live:pid=5004')
    env.remove_fake_proc(5004)
    assert tpath.exists()

    # 5. Modified-before-unlink hold: changing file bytes after manifest capture refuses unlink.
    file_specs, channel_specs, dirs = trim._collect_claude_files(str(tpath), str(run_dir), native_uuid=native)
    _, _, disk_entries, channel_entries = trim._build_claude_original(
        sid, {'generation': 1}, file_specs, runtime_channels=channel_specs, con=env.con, settings=env.settings,
    )
    tpath.write_bytes(tpath.read_bytes() + b'{"extra":true}\n')
    with pytest.raises(trim.PurgeHold, match='claude_member_changed'):
        trim._unlink_claude_verified(disk_entries, dirs, runtime_channels=channel_entries, require_dev_ino=True)
    assert tpath.exists()

    # 6. Two-purge CAS loser deletes ONLY its own staging archive and leaves winner's canonical archive intact.
    winner_archives_before = sorted(Path(env.settings.originals_dir).rglob('*.tar.gz'))
    assert len(winner_archives_before) == 1
    with env.store.write('purge') as tx:
        tx.execute(
            "UPDATE purges SET state='deleting', archive_path=?, archive_sha256='abc', members_json='[]' "
            'WHERE target=?',
            (str(winner_archives_before[0]), sid),
        )
    # Call _execute_rowed_purge as a concurrent loser expecting 'pending'; stages under p-<nonce>, hits state_changed.
    loser_kwargs = env.sweep_kwargs(exports=history.ExportIndex(env.settings))
    loser_kwargs.pop('env', None)
    with pytest.raises(trim.PurgeHold, match='state_changed:deleting'):
        trim._execute_rowed_purge(
            sid,
            expected_states=('pending',),
            automatic=False,
            caller=env.caller_id,
            **loser_kwargs,
        )
    winner_archives_after = sorted(Path(env.settings.originals_dir).rglob('*.tar.gz'))
    assert winner_archives_after == winner_archives_before
    assert not list(Path(env.settings.originals_dir).rglob('p-*'))

    # 7. Carried Claude row (boot_id IS NULL, transcript_path IS NULL): reboot gate + History witness / --path.
    env.set_cutover(BOOT_1)
    carried_uuid = _uuid(103)
    carried_sid = 'cc-' + carried_uuid
    carried_tpath = _write_jsonl(slug_dir / f'{carried_uuid}.jsonl', _claude_records('Carried', 'Yes'))
    env.insert_session(
        carried_sid,
        engine='claude',
        transcript_path=None,
        run_dir=None,
        boot_id=None,
        drained_generation=None,
    )
    env.close_via_x6(carried_sid)
    # Same boot as cutover -> holds carried_requires_reboot.
    same_boot = trim.purge_one(carried_sid, **env.sweep_kwargs())
    assert same_boot['ok'] is False and same_boot['reason'] == 'carried_requires_reboot'

    # Reboot -> without History capture or --path, holds transcript_path_not_recorded.
    env.set_boot_id(BOOT_2)
    no_path = trim.purge_one(carried_sid, **env.sweep_kwargs())
    assert no_path['ok'] is False and no_path['reason'] == 'transcript_path_not_recorded'

    # Explicit --path purges carried Claude row cleanly after reboot.
    with_path = trim.purge_one(carried_sid, **env.sweep_kwargs(), paths=[str(carried_tpath)])
    assert with_path['ok'] is True and with_path['outcome'] == 'purged'
    assert with_path['proc_unreadable'] == 0
    assert not carried_tpath.exists()
    assert f'carried_boot:{BOOT_1}->{BOOT_2}' in (env.room.purge(carried_sid)['data']['why'] or '')


def test_claude_d744_proc_unreadable_counts_without_holding_and_preserves_holds(env, tmp_path, monkeypatch):
    """Desk D-744 rev 1 (§3.9.3:6): simulated EACCES on /proc/<pid>/fd increments proc_unreadable
    and proceeds on all 4 Claude purge paths, while positive matches on later PIDs (or later fds on
    the same PID), unreadable/malformed ~/.claude/sessions/<pid>.json, malformed readable stat, and
    unreadable /proc root STILL hold fail-closed."""
    native = _uuid(104)
    sid = 'cc-' + native
    slug_dir = env.claude_projects / 'proj-d744'
    tpath = _write_jsonl(slug_dir / f'{native}.jsonl', _claude_records('D-744', 'Yes'))
    run_dir = env.host_state / native
    (run_dir / 'g000001').mkdir(parents=True, exist_ok=True)
    (run_dir / 'g000001' / 'prompt.md').write_text('prompt', encoding='utf-8')

    env.insert_session(sid, engine='claude', transcript_path=str(tpath), run_dir=str(run_dir))
    env.close_via_x6(sid)

    # Non-dumpable own-UID boot daemon (like (sd-pam) / gpg-agent --supervised): readable cmdline, EACCES on fd.
    env.add_fake_proc(6001, start_ticks=66001, cmdline=['gpg-agent', '--supervised'])
    real_iterdir = Path.iterdir
    real_readlink = os.readlink
    eacces_fd_dir = env.proc_root / '6001' / 'fd'

    def eacces_iterdir(self_path: Path):
        if self_path == eacces_fd_dir:
            raise PermissionError(13, 'Permission denied', str(self_path))
        return real_iterdir(self_path)

    monkeypatch.setattr(Path, 'iterdir', eacces_iterdir)

    # A. Positive matches on a later PID (6002 > 6001) STILL hold despite EACCES on /proc/6001/fd.
    env.add_fake_proc(
        6002,
        start_ticks=66002,
        cmdline=['/usr/bin/node', 'claude'],
        claude_session_record={'pid': 6002, 'procStart': 66002, 'bootId': BOOT_1, 'sessionId': native},
    )
    res_rec = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_rec['ok'] is False and res_rec['reason'].startswith('claude_session_record_live:pid=6002')
    env.remove_fake_proc(6002)

    env.add_fake_proc(6002, start_ticks=66002, cmdline=['claude', '--resume', native])
    res_cmd = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_cmd['ok'] is False and res_cmd['reason'].startswith('claude_cmdline_live:pid=6002')
    env.remove_fake_proc(6002)

    tasks_target = env.tmp_root / f'claude-{os.getuid()}' / 'proj-d744' / native / 'tasks' / 't1'
    env.add_fake_proc(6002, start_ticks=66002, fds={'3': str(tasks_target)})
    res_tasks = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_tasks['ok'] is False and res_tasks['reason'].startswith('claude_tasks_fd_live:pid=6002')
    env.remove_fake_proc(6002)

    env.add_fake_proc(6002, start_ticks=66002, fds={'4': str(run_dir / 'g000001' / 'prompt.md')})
    res_rd = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_rd['ok'] is False and res_rd['reason'].startswith('claude_rundir_fd_live:pid=6002')
    env.remove_fake_proc(6002)

    # B. Unreadable or malformed ~/.claude/sessions/<pid>.json STILL holds fail-closed (§3.9.8).
    env.add_fake_proc(6002, start_ticks=66002, cmdline=['/usr/bin/node'])
    bad_rec = env.claude_sessions_dir / '6002.json'
    bad_rec.write_text('{not-valid-json', encoding='utf-8')
    res_bad_rec = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_bad_rec['ok'] is False and res_bad_rec['reason'].startswith('claude_session_record_unreadable:6002:')
    bad_rec.write_text('{}', encoding='utf-8')
    real_read_text = Path.read_text

    def eacces_session_read_text(self_path: Path, *a, **kw):
        if self_path == bad_rec:
            raise PermissionError(13, 'Permission denied', str(self_path))
        return real_read_text(self_path, *a, **kw)

    monkeypatch.setattr(Path, 'read_text', eacces_session_read_text)
    res_unreadable_rec = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_unreadable_rec['ok'] is False and res_unreadable_rec['reason'].startswith('claude_session_record_unreadable:6002:')
    monkeypatch.setattr(Path, 'read_text', real_read_text)
    env.remove_fake_proc(6002)

    # C. Malformed readable /proc/<pid>/stat STILL holds fail-closed.
    p6002 = env.add_fake_proc(6002, start_ticks=66002, cmdline=['/usr/bin/node'])
    (p6002 / 'stat').write_text('6002 (broken) S not-enough-fields\n', encoding='utf-8')
    res_bad_stat = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_bad_stat['ok'] is False and res_bad_stat['reason'] == 'claude_proc_unreadable:6002/stat:malformed'
    env.remove_fake_proc(6002)

    # D. Unreadable /proc root itself STILL holds fail-closed.
    res_bad_root = trim.purge_one(sid, **env.sweep_kwargs(proc_root=tmp_path / 'missing-proc-root'))
    assert res_bad_root['ok'] is False and res_bad_root['reason'].startswith('claude_proc_unreadable:')

    # E. Single unreadable fd on a PID increments proc_unreadable and STILL checks remaining fds on that PID.
    env.add_fake_proc(
        6003,
        start_ticks=66003,
        fds={'3': '/tmp/benign', '4': str(run_dir / 'g000001' / 'prompt.md')},
    )

    def eacces_fd3_readlink(p, *a, **kw):
        if str(p).endswith('/6003/fd/3'):
            raise PermissionError(13, 'Permission denied', str(p))
        return real_readlink(p, *a, **kw)

    monkeypatch.setattr(os, 'readlink', eacces_fd3_readlink)
    res_same_pid_fd = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_same_pid_fd['ok'] is False and res_same_pid_fd['reason'].startswith('claude_rundir_fd_live:pid=6003')
    monkeypatch.setattr(os, 'readlink', real_readlink)
    env.remove_fake_proc(6003)

    # F. With ONLY EACCES on /proc/6001/fd, rowed Claude purge (_execute_rowed_purge) SUCCEEDS with proc_unreadable == 1.
    assert tpath.exists() and run_dir.exists()
    res_rowed = trim.purge_one(sid, **env.sweep_kwargs())
    assert res_rowed['ok'] is True and res_rowed['outcome'] == 'purged'
    assert res_rowed['proc_unreadable'] == 1
    assert not tpath.exists() and not run_dir.exists()
    assert Path(res_rowed['archive_path']).is_file()

    # G. Rowed Claude crash-in-deleting recovery (_recover_deleting_rowed) SUCCEEDS with proc_unreadable == 1.
    rec_native = _uuid(105)
    rec_sid = 'cc-' + rec_native
    rec_tpath = _write_jsonl(slug_dir / f'{rec_native}.jsonl', _claude_records('Recover', 'Yes'))
    env.insert_session(rec_sid, engine='claude', transcript_path=str(rec_tpath), run_dir=None)
    env.close_via_x6(rec_sid)
    fspecs, fchans, fdirs = trim._collect_claude_files(str(rec_tpath), None, native_uuid=rec_native)
    rec_apath, rec_asha, rec_entries, _ = trim._build_claude_original(
        rec_sid, {'generation': 1}, fspecs, runtime_channels=fchans, con=env.con, settings=env.settings,
    )
    with env.store.write('purge') as tx:
        tx.execute(
            "UPDATE purges SET state='deleting', archive_path=?, archive_sha256=?, members_json=? WHERE target=?",
            (str(rec_apath), rec_asha, json.dumps([e['path'] for e in rec_entries] + list(fdirs)), rec_sid),
        )
    res_recover = trim.purge_one(rec_sid, **env.sweep_kwargs())
    assert res_recover['ok'] is True and res_recover['outcome'] == 'purged'
    assert res_recover['proc_unreadable'] == 1
    assert not rec_tpath.exists()

    # H. Foreign Claude plain delete AND foreign deleting recovery (_execute_foreign_purge) SUCCEED with proc_unreadable == 1.
    for_native = _uuid(106)
    for_target = f'foreign:claude:{for_native}'
    for_tpath = _write_jsonl(slug_dir / f'{for_native}.jsonl', _claude_records('Foreign', 'Plain'))
    res_foreign = trim.purge_one(for_target, **env.sweep_kwargs(), paths=[str(for_tpath)])
    assert res_foreign['ok'] is True and res_foreign['outcome'] == 'purged'
    assert res_foreign['proc_unreadable'] == 1
    assert not for_tpath.exists()

    for_rec_native = _uuid(107)
    for_rec_target = f'foreign:claude:{for_rec_native}'
    for_rec_tpath = _write_jsonl(slug_dir / f'{for_rec_native}.jsonl', _claude_records('Foreign', 'Recover'))
    with env.store.write('purge') as tx:
        tx.execute(
            'INSERT INTO purges (target, engine, engine_session_id, state, plan_count, '
            'archive_path, archive_sha256, members_json, started_at, started_by, ended_at, why) '
            "VALUES (?, 'claude', ?, 'deleting', 0, NULL, NULL, ?, '2026-12-16T00:00:00Z', 'operator', NULL, NULL)",
            (for_rec_target, for_rec_native, json.dumps([str(for_rec_tpath)])),
        )
    res_foreign_rec = trim.purge_one(for_rec_target, **env.sweep_kwargs())
    assert res_foreign_rec['ok'] is True and res_foreign_rec['outcome'] == 'purged'
    assert res_foreign_rec['proc_unreadable'] == 1
    assert not for_rec_tpath.exists()


# ------------------------------------------------------------------ 2. OpenCode round-trip & in-use holds


def _oc_info(sid: str, *, parent_id: str | None = None, updated: int = CREATED_MS + 1000, suspended=None) -> dict:
    times = {'created': CREATED_MS, 'updated': updated}
    if suspended is not None:
        times['suspended'] = suspended
    return {
        'id': sid,
        'parentID': parent_id,
        'title': f'Session {sid}',
        'location': {'directory': '/synthetic/opencode'},
        'time': times,
    }


def _oc_messages(prefix: str = 'm', *, settled: bool = True) -> list[dict]:
    assistant_time = {'created': CREATED_MS + 200}
    if settled:
        assistant_time['completed'] = CREATED_MS + 300
    return [
        {'id': f'{prefix}-1', 'type': 'user', 'text': 'OpenCode prompt', 'time': {'created': CREATED_MS + 100}},
        {'id': f'{prefix}-2', 'type': 'assistant', 'text': 'OpenCode answer', 'time': assistant_time},
    ]


def test_opencode_c7_round_trip_with_child_local_http_server_delete_shrink_restore_repurge(env, tmp_path, monkeypatch):
    srv = _LocalOpenCodeServer(tmp_path / 'opencode-store')
    srv.start(monkeypatch)
    try:
        parent_id = 'ses_oc_parent'
        child_id = 'ses_oc_parent_child'
        p_info, p_msgs = _oc_info(parent_id), _oc_messages('p')
        c_info, c_msgs = _oc_info(child_id, parent_id=parent_id), _oc_messages('c')
        srv.put_session(p_info, p_msgs)
        srv.put_session(c_info, c_msgs)

        env.insert_session(parent_id, engine='opencode')
        env.insert_session(child_id, engine='opencode')
        env.close_via_x6(parent_id)
        env.close_via_x6(child_id)

        # Capture both into History archive so oc_history.verified matches live witness.
        oc_sources = history.Sources(projects=env.claude_projects, opencode=oc_client, room=env.room)
        cap = history.archive(env.con, history.Selection(), sources=oc_sources, room=env.room, settings=env.settings)
        assert cap['failed'] == 0 and cap['archived'] == 2

        bytes_before = _dir_bytes(srv.store_dir)
        assert bytes_before > 0

        # Step 3 plan -> notice passed -> Step 2 archives both and deletes leaves-first.
        sw1 = trim.sweep_purges(**env.sweep_kwargs(sources=oc_sources, opencode=oc_client))
        assert {p['target'] for p in sw1['planned']} == {parent_id, child_id}
        env.mark_notice(sw1['notice_key'], 'passed')

        preview = trim.trim_one(
            parent_id, dry_run=True, print_report=False,
            **env.sweep_kwargs(sources=oc_sources, opencode=oc_client),
        )['purge']
        assert preview['ok'] is True and preview['members'] == [child_id, parent_id]
        assert {a['target'] for a in preview['required_actions'] if a['action'] == 'publish_original'} == {
            parent_id, child_id,
        }
        assert srv.delete_log == [] and not Path(env.settings.originals_dir).exists()
        sw2 = trim.sweep_purges(**env.sweep_kwargs(sources=oc_sources, opencode=oc_client))
        assert any(p['target'] == parent_id for p in sw2['purged'])
        assert srv.delete_log == [child_id, parent_id]  # leaves-first, root last!
        assert _dir_bytes(srv.store_dir) == 0 and _dir_bytes(srv.store_dir) < bytes_before
        assert env.room.purge(parent_id)['data']['state'] == 'purged'
        assert env.room.purge(child_id)['data']['state'] == 'purged'

        # Restore parents-first via real oc_client.oc_import_session over loopback HTTP.
        restored = trim.restore_purged(
            parent_id,
            con=env.con,
            settings=env.settings,
            sources=oc_sources,
            room=env.room,
            store=env.store,
            import_session=oc_client.oc_import_session,
            env={'OPENCODE_SESSION_ID': env.caller_id},
            require_caller=True,
        )
        assert srv.import_log == [parent_id, child_id]  # parents-first!
        assert [c['outcome'] for c in restored['conversations']] == ['restored', 'restored']
        assert sorted(restored['purges_restored']) == sorted([parent_id, child_id])
        assert env.room.purge(parent_id)['data']['state'] == 'restored'
        assert env.room.purge(child_id)['data']['state'] == 'restored'
        assert srv.get_session_record(parent_id)['info'] == p_info
        assert srv.get_session_record(child_id)['messages'] == c_msgs

        # Explicit purge_one purges the restored tree again (leaves-first).
        srv.delete_log.clear()
        repurged = trim.purge_one(
            parent_id,
            **env.sweep_kwargs(sources=oc_sources, opencode=oc_client, env={'OPENCODE_SESSION_ID': env.caller_id}),
            require_caller=True,
        )
        assert repurged['ok'] is True and repurged['outcome'] == 'purged'
        assert srv.delete_log == [child_id, parent_id]
        assert _dir_bytes(srv.store_dir) == 0
        assert env.room.purge(parent_id)['data']['state'] == 'purged'
        assert env.room.purge(child_id)['data']['state'] == 'purged'
    finally:
        srv.stop()


def test_opencode_in_use_holds_and_last_read_recheck_withdraw(env, tmp_path, monkeypatch):
    srv = _LocalOpenCodeServer(tmp_path / 'opencode-holds')
    srv.start(monkeypatch)
    try:
        sid = 'ses_oc_hold'
        info, msgs = _oc_info(sid), _oc_messages('h')
        srv.put_session(info, msgs)
        env.insert_session(sid, engine='opencode')
        env.close_via_x6(sid)
        oc_sources = history.Sources(projects=env.claude_projects, opencode=oc_client, room=env.room)
        kwargs = env.sweep_kwargs(sources=oc_sources, opencode=oc_client)

        # 1. Active session in /api/session/active
        srv.active[sid] = {'state': 'busy'}
        r1 = trim.purge_one(sid, **kwargs)
        assert r1['ok'] is False and r1['reason'] == f'opencode_active:{sid}'
        srv.active.clear()

        # 2. Non-empty /api/session/:id/inbox
        srv.inboxes[sid] = [{'id': 'inb-1'}]
        r2 = trim.purge_one(sid, **kwargs)
        assert r2['ok'] is False and r2['reason'] == f'opencode_inbox_nonempty:{sid}'
        srv.inboxes.clear()

        # 3. Active /api/experimental/job
        srv.jobs[sid] = [{'id': 'job-1'}]
        r3 = trim.purge_one(sid, **kwargs)
        assert r3['ok'] is False and r3['reason'] == f'opencode_job_active:{sid}'
        srv.jobs.clear()

        # 4. time.suspended set
        srv.put_session(_oc_info(sid, suspended=CREATED_MS + 5000), msgs)
        r4 = trim.purge_one(sid, **kwargs)
        assert r4['ok'] is False and r4['reason'] == f'opencode_suspended:{sid}'

        # 5. Unsettled assistant message
        srv.put_session(info, _oc_messages('h', settled=False))
        r5 = trim.purge_one(sid, **kwargs)
        assert r5['ok'] is False and r5['reason'] == f'opencode_unsettled_message:{sid}'

        # 6. Last-read recheck after deleting tombstone: time.updated changes -> withdrawn, zero DELETE!
        srv.put_session(info, msgs)
        calls = {'n': 0}

        def bump_on_second_active_read():
            calls['n'] += 1
            if calls['n'] == 2:
                bumped = _oc_info(sid, updated=CREATED_MS + 99999)
                srv._session_file(sid).write_text(json.dumps({'info': bumped, 'messages': msgs}), encoding='utf-8')

        srv.on_before_recheck = bump_on_second_active_read
        r6 = trim.purge_one(sid, **kwargs)
        srv.on_before_recheck = None
        assert r6['ok'] is False and r6['reason'] == f'opencode_updated_before_delete:{sid}'
        assert srv.delete_log == []
        assert env.room.purge(sid)['data']['state'] == 'withdrawn'
        assert srv.get_session_record(sid) is not None
    finally:
        srv.stop()


# ------------------------------------------------------------------ 3. Antigravity (Neon) purge-only round-trip


def test_antigravity_c7_purge_only_round_trip_with_child_live_open_capture_and_restore_refusal(env):
    c0 = _uuid(201)
    c_child = _uuid(202)
    c_owned = _uuid(203)
    sid = 'agy-' + _uuid(211)
    owned_sid = 'agy-' + _uuid(212)

    files_c0 = env.create_neon_native(c0, records=_neon_records('Turn 1 open', 'Reply 1 open'))
    files_child = env.create_neon_native(c_child, parent_cid=c0)
    files_owned = env.create_neon_native(c_owned, parent_cid=c0)

    run_dir = env.host_state / 'antigravity' / _uuid(211)
    (run_dir / 'g000001').mkdir(parents=True, exist_ok=True)
    (run_dir / 'g000001' / 'stdout.bin').write_bytes(b'wire-spool-' * 64)
    run_scope = '/engine-room.slice/agy-211-g1.scope'
    env.set_scope_populated(run_scope, 0)

    env.insert_session(
        sid,
        engine='antigravity',
        engine_session_id=c0,
        transcript_path=str(files_c0['transcript']),
        run_dir=str(run_dir),
        run_scope=run_scope,
        generation=1,
        drained_generation=1,
        boot_id=BOOT_1,
        close_requested_at=None,
    )
    # Owned descendant session stays open -> its native conversation MUST be excluded from C0's closure!
    env.insert_session(
        owned_sid,
        engine='antigravity',
        engine_session_id=c_owned,
        transcript_path=str(files_owned['transcript']),
        close_requested_at=None,
    )

    # A. Live open capture while a separate SQLite exclusive transaction locks C0.db (zero F_OFD_SETLK on live capture!).
    holder = sqlite3.connect(str(files_c0['db']), isolation_level=None)
    holder.execute('BEGIN EXCLUSIVE')
    try:
        env.set_attested_unit('oc-history-capture.service')
        cap = history.archive(
            env.con,
            history.Selection(),
            sources=history.Sources(projects=env.claude_projects, opencode=_EmptyOpenCode(), room=env.room),
            room=env.room,
            settings=env.settings,
            engine_store=env.store,
            require_caller=True,
        )
        env.set_attested_unit('oc-history-sweep.service')
        assert cap['failed'] == 0
        assert f'antigravity:{sid}' in cap['written']
        hc1 = env.room.history_capture(sid)['data']
        assert hc1['status'] == 'captured'
        assert hc1['source_path'] == str(files_c0['transcript'])
    finally:
        holder.rollback()
        holder.close()
    # Ensure uncheckpointed -wal / -shm sidecars exist on disk to prove exact -wal -> -shm -> .db unlink order.
    files_c0['wal'].write_bytes(b'wal-bytes-' * 64)
    files_c0['shm'].write_bytes(b'shm-bytes-' * 64)

    # B. Close sid via real X6 and append Turn 2 AFTER live capture (purge MUST re-hash & run final capture under F_OFD_SETLK).
    env.close_via_x6(sid)
    assert env.room.purge(sid)['data']['state'] == 'pending'
    with files_c0['transcript'].open('ab') as fh:
        fh.write((json.dumps({
            'step_index': 3,
            'type': 'USER_INPUT',
            'source': 'USER_EXPLICIT',
            'created_at': '2026-10-01T12:01:00Z',
            'content': 'Turn 2 appended before purge',
        }) + '\n').encode('utf-8'))

    bytes_before = _dir_bytes(env.agy_root) + _dir_bytes(run_dir)
    assert bytes_before > 0

    # C. Step 3 plan -> notice passed -> Step 2 final capture under F_OFD_SETLK + ordered delete, ZERO .tar.gz.
    sw1 = trim.sweep_purges(**env.sweep_kwargs())
    assert [p['target'] for p in sw1['planned']] == [sid]
    env.mark_notice(sw1['notice_key'], 'passed')

    sw2 = trim.sweep_purges(**env.sweep_kwargs())
    assert len(sw2['purged']) == 1 and sw2['purged'][0]['target'] == sid
    prow = env.room.purge(sid)['data']
    assert prow['state'] == 'purged'
    assert prow['archive_path'] is None and prow['archive_sha256'] is None

    # Verify exact unlink order recorded in members_json: run_dir -> brain -> annotations -> -wal -> -shm -> .db last.
    members = json.loads(prow['members_json'])
    idx_run = members.index(str(run_dir))
    idx_brain_c0 = members.index(str(files_c0['brain']))
    idx_ann_c0 = members.index(str(files_c0['ann']))
    idx_wal_c0 = members.index(str(files_c0['wal']))
    idx_shm_c0 = members.index(str(files_c0['shm']))
    idx_db_c0 = members.index(str(files_c0['db']))
    assert idx_run < idx_brain_c0 < idx_ann_c0 < idx_wal_c0 < idx_shm_c0 < idx_db_c0
    assert str(files_child['db']) in members
    assert str(files_owned['db']) not in members

    # Verify C0, C_child, and run_dir are gone, C_owned is untouched, store is smaller, zero .tar.gz written.
    assert not run_dir.exists()
    for fset in (files_c0, files_child):
        for path in (fset['brain'], fset['ann'], fset['wal'], fset['shm'], fset['db']):
            assert not path.exists()
    assert files_owned['db'].exists() and files_owned['brain'].exists()
    assert _dir_bytes(env.agy_root) + _dir_bytes(run_dir) < bytes_before
    originals_dir = Path(env.settings.originals_dir)
    assert not originals_dir.exists() or not list(originals_dir.rglob('antigravity-*.tar.gz'))

    # Reduced History contains BOTH Turn 1 and Turn 2 and matches history_captures!
    stored_row, turns = history.stored_turns(env.con, f'antigravity:{sid}')
    assert any('Turn 2 appended before purge' in t['text'] for t in turns)
    hc2 = env.room.history_capture(sid)['data']
    assert hc2['status'] == 'captured' and hc2['body_sha256'] == stored_row['body_sha256']
    assert hc2['source_size'] > hc1['source_size']

    # D. Post-C7 restore refuses antigravity_not_archived.
    refused = trim.restore_purged(
        sid,
        con=env.con,
        settings=env.settings,
        room=env.room,
        store=env.store,
        env={'OPENCODE_SESSION_ID': env.caller_id},
        require_caller=True,
    )
    assert refused['conversations'][0]['outcome'] == 'refused'
    assert refused['conversations'][0]['code'] == 'antigravity_not_archived'

    # Contrast: existing pre-cutover antigravity-agy-*.tar.gz (no F2 purge row) stays restorable files-only!
    pre_host_uuid = _uuid(219)
    pre_sid = 'agy-' + pre_host_uuid
    pre_native = _uuid(220)
    pre_key = 'antigravity:' + pre_sid
    env.insert_session(pre_sid, engine='antigravity', close_requested_at=150.0, boot_id=None, drained_generation=None)
    pre_archive = Path(env.settings.originals_dir) / '2026-10' / f'antigravity-{pre_sid}.tar.gz'
    pre_archive.parent.mkdir(parents=True, exist_ok=True)
    meta_bytes = json.dumps({
        'execution_id': pre_sid, 'host_uuid': pre_host_uuid, 'native_session_id': pre_native, 'cwd': '/pre',
    }).encode('utf-8')
    brain_bytes = b'pre-cutover-note'
    pre_files = {'agy-meta.json': meta_bytes, f'native/brain/{pre_native}/note.txt': brain_bytes}
    pre_manifest = {
        'format': 'session-history-original', 'format_version': 2, 'backend': 'antigravity',
        'id': pre_sid, 'key': pre_key, 'witnesses': {pre_key: {'kind': 'pre-cutover'}},
        'files': [{'name': n, 'bytes': len(d), 'sha256': hashlib.sha256(d).hexdigest()} for n, d in pre_files.items()],
    }
    with tarfile.open(pre_archive, 'w:gz') as tf:
        for name, data in [('manifest.json', json.dumps(pre_manifest).encode('utf-8')), *pre_files.items()]:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    env.con.execute(
        'INSERT INTO sessions (key,unit_key,backend,id,native_uuid,kind,created_at,models_json,levels_json,'
        'turns,turn_facts_json,source_json,raw_bytes,witness,body_sha256,body_bytes,archived_at,pruned_at,archive_version) '
        "VALUES (?,?, 'antigravity', ?, ?, 'session', ?, '[]', '[]', 0, '{}', '{}', 0, '{}', '', 0, 1, 500, 5)",
        (pre_key, 'session:' + pre_key, pre_sid, pre_host_uuid, CREATED_MS),
    )
    env.con.commit()
    pre_res = trim.restore_purged(
        pre_key,
        con=env.con,
        settings=env.settings,
        room=env.room,
        antigravity_root=env.agy_root,
    )
    assert pre_res['conversations'][0]['outcome'] == 'restored'
    assert pre_res['conversations'][0]['resumability'] == 'readable, not resumable'
    assert (env.agy_root / 'brain' / pre_native / 'note.txt').read_bytes() == brain_bytes


# ------------------------------------------------------------------ 4. Antigravity honest holds & explicit overrides


def test_antigravity_honest_holds_explicit_transcript_path_no_transcript_and_null_esid(env):
    # Case A: NULL transcript_path with valid C0 -> sweep holds honestly; explicit --transcript-path captures & purges.
    c1 = _uuid(301)
    s1 = 'agy-' + _uuid(311)
    f1 = env.create_neon_native(c1)
    rd1 = env.host_state / 'antigravity' / _uuid(311)
    rd1.mkdir(parents=True)
    scope1 = '/engine-room.slice/agy-311-g1.scope'
    env.set_scope_populated(scope1, 0)
    env.insert_session(s1, engine='antigravity', engine_session_id=c1, transcript_path=None,
                       run_dir=str(rd1), run_scope=scope1)
    env.close_via_x6(s1)

    sw_p = trim.sweep_purges(**env.sweep_kwargs())
    env.mark_notice(sw_p['notice_key'], 'passed')
    sw_hold = trim.sweep_purges(**env.sweep_kwargs())
    assert any(w['target'] == s1 and w['why'] == 'transcript_path_not_recorded' for w in sw_hold['withdrawn'])
    assert f1['db'].exists() and rd1.exists()

    exp_cap = trim.purge_one(s1, **env.sweep_kwargs(), transcript_path=str(f1['transcript']))
    assert exp_cap['ok'] is True and exp_cap['outcome'] == 'purged'
    assert env.room.history_capture(s1)['data']['status'] == 'captured'
    assert not f1['db'].exists() and not rd1.exists()

    # Case B: NULL transcript_path with --no-transcript -> operator_waived when zero siblings have a path.
    c2 = _uuid(302)
    s2 = 'agy-' + _uuid(312)
    f2 = env.create_neon_native(c2)
    rd2 = env.host_state / 'antigravity' / _uuid(312)
    rd2.mkdir(parents=True)
    scope2 = '/engine-room.slice/agy-312-g1.scope'
    env.set_scope_populated(scope2, 0)
    env.insert_session(s2, engine='antigravity', engine_session_id=c2, transcript_path=None,
                       run_dir=str(rd2), run_scope=scope2)
    env.close_via_x6(s2)

    exp_waive = trim.purge_one(s2, **env.sweep_kwargs(), no_transcript=True)
    assert exp_waive['ok'] is True and exp_waive['outcome'] == 'purged'
    hc_waive = env.room.history_capture(s2)['data']
    assert hc_waive['status'] == 'operator_waived'
    assert all(hc_waive[col] is None for col in ('source_path', 'source_sha256', 'source_size', 'archive_key', 'body_sha256'))
    assert not f2['db'].exists() and not rd2.exists()

    # Case C: --no-transcript REFUSED sibling_has_transcript_path when a sibling in owners(C) carries transcript_path.
    c3 = _uuid(303)
    s3_a = 'agy-' + _uuid(313)
    s3_b = 'agy-' + _uuid(314)
    f3 = env.create_neon_native(c3)
    scope3 = '/engine-room.slice/agy-313-g1.scope'
    env.set_scope_populated(scope3, 0)
    env.insert_session(s3_a, engine='antigravity', engine_session_id=c3, transcript_path=None, run_scope=scope3)
    env.insert_session(s3_b, engine='antigravity', engine_session_id=c3, transcript_path=str(f3['transcript']), run_scope=scope3)
    env.close_via_x6(s3_a)
    env.close_via_x6(s3_b)
    refused_waive = trim.purge_one(s3_a, **env.sweep_kwargs(), no_transcript=True)
    assert refused_waive['ok'] is False and refused_waive['reason'] == 'sibling_has_transcript_path'
    assert env.room.history_capture(s3_a)['ok'] is False
    assert f3['db'].exists()

    # Case D: NULL engine_session_id -> automatic sweep holds engine_session_id_not_recorded;
    # explicit --no-transcript deletes ONLY run_dir; two NULL engine_session_id rows are NEVER grouped.
    s4_a = 'agy-' + _uuid(315)
    s4_b = 'agy-' + _uuid(316)
    rd4_a = env.host_state / 'antigravity' / _uuid(315)
    rd4_a.mkdir(parents=True)
    (rd4_a / 'spool.bin').write_bytes(b'data')
    scope4 = '/engine-room.slice/agy-315-g1.scope'
    env.set_scope_populated(scope4, 0)
    env.insert_session(s4_a, engine='antigravity', engine_session_id=None, transcript_path=None,
                       run_dir=str(rd4_a), run_scope=scope4)
    # s4_b stays OPEN with NULL engine_session_id -> proves NULL rows are never grouped as siblings!
    env.insert_session(s4_b, engine='antigravity', engine_session_id=None, transcript_path=None, close_requested_at=None)
    env.close_via_x6(s4_a)

    sw_null = trim.sweep_purges(**env.sweep_kwargs())
    assert (s4_a, 'engine_session_id_not_recorded') in sw_null['held']
    assert rd4_a.exists()

    exp_null = trim.purge_one(s4_a, **env.sweep_kwargs(), no_transcript=True)
    assert exp_null['ok'] is True and exp_null['outcome'] == 'purged'
    assert not rd4_a.exists()
    assert env.room.purge(s4_a)['data']['why'] == 'run_dir_only'


@pytest.mark.parametrize(
    ('later_boot', 'recorded_path', 'reason'),
    [(True, False, None), (False, False, 'carried_requires_reboot'),
     (True, True, 'sibling_has_transcript_path')],
)
def test_keyed_purge_preview_and_apply_share_carried_neon_assessment(
    env, later_boot, recorded_path, reason,
):
    """A first-time Room key needs no archive row; preview never performs apply preparation."""
    cid, sid = _uuid(1301), 'agy-' + _uuid(1311)
    files = env.create_neon_native(cid)
    run_dir = env.host_state / 'antigravity' / _uuid(1311)
    run_dir.mkdir(parents=True)
    (run_dir / 'spool.bin').write_bytes(b'Fixture native spool')
    env.set_cutover(BOOT_1)
    env.set_boot_id(BOOT_2 if later_boot else BOOT_1)
    env.insert_session(
        sid, engine='antigravity', engine_session_id=cid,
        transcript_path=str(files['transcript']) if recorded_path else None,
        run_dir=str(run_dir), boot_id=None, pid=None, pid_start=None,
        drained_generation=None, run_scope=None, close_requested_at=200.0,
    )
    assert env.room.purge(sid)['ok'] is False
    assert env.room.history_capture(sid)['ok'] is False
    assert env.con.execute('SELECT 1 FROM sessions WHERE id=?', (sid,)).fetchone() is None

    def snapshots():
        with env.store.read_snapshot() as snap:
            engine = {
                table: [dict(row) for row in snap.read('SELECT * FROM ' + table)]
                for table in ('sessions', 'purges', 'purge_uses', 'history_captures')
            }
        native = {
            str(path.relative_to(env.root)): path.read_bytes()
            for root in (env.agy_root, env.host_state)
            for path in root.rglob('*') if path.is_file()
        }
        return engine, tuple(env.con.iterdump()), native

    before = snapshots()
    preview = trim.trim_one(
        sid, dry_run=True, print_report=False, no_transcript=True, **env.sweep_kwargs(),
    )
    assert preview['failures'] == []
    assessment = preview['purge']
    assert assessment['dry_run'] is True
    assert assessment['target'] == sid and assessment['engine'] == 'antigravity'
    assert assessment.get('reason') == reason
    assert snapshots() == before
    assert preview['deleted'] == []
    if reason is None:
        assert assessment['ok'] is True
        actions = {item['action'] for item in assessment['required_actions']}
        assert {'insert_pending', 'record_operator_waiver'} <= actions
    else:
        assert assessment['ok'] is False

    applied = trim.purge_one(
        sid, no_transcript=True, require_caller=True,
        **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}),
    )
    if reason is None:
        assert applied['ok'] is True and applied['outcome'] == 'purged'
        assert env.room.history_capture(sid)['data']['status'] == 'operator_waived'
        assert not files['db'].exists() and not run_dir.exists()
    else:
        assert applied['ok'] is False and applied['reason'] == reason
        assert files['db'].exists() and run_dir.exists()


@pytest.mark.parametrize('malformed', [False, True])
def test_keyed_preview_neon_capture_is_read_only_and_keeps_strict_decode(env, monkeypatch, malformed):
    cid, sid = _uuid(1321), 'agy-' + _uuid(1331)
    files = env.create_neon_native(cid)
    if malformed:
        files['transcript'].write_bytes(b'{invalid JSON}\n')
    scope = '/engine-room.slice/agy-preview-g1.scope'
    env.set_scope_populated(scope, 0)
    env.insert_session(
        sid, engine='antigravity', engine_session_id=cid, transcript_path=str(files['transcript']),
        run_scope=scope, close_requested_at=200.0,
    )
    source_before = files['transcript'].read_bytes()
    archive_before = tuple(env.con.iterdump())

    def forbidden(*args, **kwargs):
        raise AssertionError('A preview must not enter a writer')

    with monkeypatch.context() as reading:
        reading.setattr(env.store, 'write', forbidden)
        reading.setattr(history, 'write_session', forbidden)
        reading.setattr(history, 'seed_missing', forbidden)
        reading.setattr(trim, '_publish_original', forbidden)
        preview = trim.trim_one(sid, dry_run=True, print_report=False, **env.sweep_kwargs())['purge']
    assert tuple(env.con.iterdump()) == archive_before
    assert env.room.history_capture(sid)['ok'] is False and env.room.purge(sid)['ok'] is False
    assert files['transcript'].read_bytes() == source_before and files['db'].exists()
    if malformed:
        assert preview['reason'].startswith('capture_decode_failed:')
    else:
        assert preview['ok'] is True
        assert 'capture_neon' in {a['action'] for a in preview['required_actions']}
    applied = trim.purge_one(sid, **env.sweep_kwargs())
    if malformed:
        assert applied['reason'] == preview['reason']
    else:
        assert applied['ok'] is True
        assert env.room.history_capture(sid)['data']['status'] == 'captured'


# ------------------------------------------------------------------ 5. Real F_OFD_SETLK conflict, scope populated, failed capture


def test_antigravity_real_ofd_lock_conflict_scope_populated_and_failed_capture_hold(env):
    c0 = _uuid(401)
    sid = 'agy-' + _uuid(411)
    files = env.create_neon_native(c0)
    rd = env.host_state / 'antigravity' / _uuid(411)
    rd.mkdir(parents=True)
    (rd / 'stdout.bin').write_bytes(b'wire')
    scope = '/engine-room.slice/agy-411-g1.scope'
    env.set_scope_populated(scope, 0)

    env.insert_session(sid, engine='antigravity', engine_session_id=c0,
                       transcript_path=str(files['transcript']), run_dir=str(rd), run_scope=scope)
    env.close_via_x6(sid)

    # 1. Real subprocess holding a SQLite EXCLUSIVE lock on C0.db -> F_OFD_SETLK conflicts & F_OFD_GETLK names PID!
    holder_script = (
        'import os, sqlite3, sys\n'
        'con = sqlite3.connect(sys.argv[1], isolation_level=None)\n'
        'con.execute("BEGIN EXCLUSIVE")\n'
        'sys.stdout.write(f"{os.getpid()}\\n")\n'
        'sys.stdout.flush()\n'
        'sys.stdin.read()\n'
        'con.rollback()\n'
        'con.close()\n'
    )
    proc = subprocess.Popen(
        [sys.executable, '-c', holder_script, str(files['db'])],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        holder_pid = int(proc.stdout.readline().strip())
        assert holder_pid == proc.pid
        locked_res = trim.purge_one(sid, **env.sweep_kwargs())
        assert locked_res['ok'] is False
        assert locked_res['reason'] == f'sqlite_lock_held:{c0}.db:pid={holder_pid}'
        assert files['db'].exists() and rd.exists()
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)

    # 2. Populated run_scope (cgroup.events populated 1) holds on same boot.
    env.set_scope_populated(scope, 1)
    pop_res = trim.purge_one(sid, **env.sweep_kwargs())
    assert pop_res['ok'] is False and pop_res['reason'] == 'run_scope_populated'
    assert files['db'].exists() and rd.exists()
    env.set_scope_populated(scope, 0)

    # 3. Failed Neon capture (corrupt JSONL) withdraws capture_decode_failed, writes NO history_captures, deletes nothing!
    files['transcript'].write_bytes(b'{"broken json\n')
    sw1 = trim.sweep_purges(**env.sweep_kwargs())
    env.mark_notice(sw1['notice_key'], 'passed')
    sw2 = trim.sweep_purges(**env.sweep_kwargs())
    assert any(
        w['target'] == sid
        and w['why'].startswith('capture_decode_failed:')
        and len(w['why']) > len('capture_decode_failed:')
        for w in sw2['withdrawn']
    )
    assert env.room.purge(sid)['data']['state'] == 'withdrawn'
    assert env.room.history_capture(sid)['ok'] is False
    assert files['db'].exists() and rd.exists()


# ------------------------------------------------------------------ 6. Notice returned, W_this_run, purge_uses, sibling cohort


def test_notice_returned_sticky_replan_w_this_run_purge_uses_and_sibling_cohort(env):
    # A. plan_returned is sticky across sweeps until explicit --replan; re-plan increments plan_count & changes key.
    c_ret = _uuid(501)
    s_ret = 'agy-' + _uuid(511)
    f_ret = env.create_neon_native(c_ret)
    scope_ret = '/engine-room.slice/agy-511-g1.scope'
    env.set_scope_populated(scope_ret, 0)
    env.insert_session(s_ret, engine='antigravity', engine_session_id=c_ret,
                       transcript_path=str(f_ret['transcript']), run_scope=scope_ret)
    env.close_via_x6(s_ret)

    sw1 = trim.sweep_purges(**env.sweep_kwargs())
    k1 = sw1['notice_key']
    assert k1 == trim._plan_notice_key([(s_ret, 0)])
    env.mark_notice(k1, 'returned', returned_why='dropped')

    sw2 = trim.sweep_purges(**env.sweep_kwargs())
    assert sw2['plan_returned'] == [{'target': s_ret, 'why': 'plan_notice_returned:dropped'}]
    assert env.room.purge(s_ret)['data']['state'] == 'plan_returned'
    assert sw2['planned'] == []  # NOT re-planned!

    # Next sweep ALSO skips sticky plan_returned.
    sw3 = trim.sweep_purges(**env.sweep_kwargs())
    assert sw3['planned'] == []
    assert env.room.purge(s_ret)['data']['state'] == 'plan_returned'

    # Explicit --replan resets plan_returned -> pending; subsequent sweep re-plans with plan_count=2 and new key!
    rep = trim.replan_purge(
        s_ret,
        room=env.room,
        store=env.store,
        env={'OPENCODE_SESSION_ID': env.caller_id},
        require_caller=True,
    )
    assert rep['ok'] is True and rep['state'] == 'pending'
    sw4 = trim.sweep_purges(**env.sweep_kwargs())
    k2 = sw4['notice_key']
    assert k2 != k1 and k2 == trim._plan_notice_key([(s_ret, 1)])
    assert env.room.purge(s_ret)['data']['plan_count'] == 2

    # B. W_this_run: Step-2 withdrawal excludes target from Step-3 re-plan in the SAME run!
    env.mark_notice(k2, 'passed')
    env.set_scope_populated(scope_ret, 1)  # causes Step 2 withdrawal
    sw5 = trim.sweep_purges(**env.sweep_kwargs())
    assert any(w['target'] == s_ret and w['why'] == 'run_scope_populated' for w in sw5['withdrawn'])
    assert sw5['planned'] == []  # excluded by W_this_run in the SAME run!
    assert env.room.purge(s_ret)['data']['state'] == 'withdrawn'
    assert env.room.purge(s_ret)['data']['plan_count'] == 2

    # Next sweep (after scope empties) re-plans it with plan_count=3 and new key.
    env.set_scope_populated(scope_ret, 0)
    sw6 = trim.sweep_purges(**env.sweep_kwargs())
    assert [p['target'] for p in sw6['planned']] == [s_ret]
    assert env.room.purge(s_ret)['data']['plan_count'] == 3
    env.mark_notice(sw6['notice_key'], 'passed')
    sw7 = trim.sweep_purges(**env.sweep_kwargs())
    assert [p['target'] for p in sw7['purged']] == [s_ret]

    # C. purge_uses live hold + boot-only reconciliation (ZERO after-the-fact drained_generation reconciliation!).
    from engine.purge.fillers import on_purge_fence, reconcile_purge_uses_for_boot

    c_use = _uuid(502)
    s_use = 'agy-' + _uuid(512)
    s_forker = 'agy-' + _uuid(513)
    f_use = env.create_neon_native(c_use)
    scope_use = '/engine-room.slice/agy-512-g1.scope'
    env.set_scope_populated(scope_use, 0)
    env.insert_session(s_use, engine='antigravity', engine_session_id=c_use,
                       transcript_path=str(f_use['transcript']), run_scope=scope_use)
    # Forker session already has drained_generation == generation, yet its purge_uses row stays active on same boot!
    env.insert_session(s_forker, engine='antigravity', generation=1, drained_generation=1, boot_id=BOOT_1)
    env.close_via_x6(s_use)
    with env.store.write('purge') as tx:
        on_purge_fence(
            tx,
            phase='start',
            session=s_forker,
            engine='antigravity',
            source=c_use,
            generation=1,
            now='2026-10-01T12:00:00Z',
        )
    # Same-boot reconcile_purge_uses_for_boot must NOT end same-boot active row even though forker is drained!
    with env.store.write('purge') as tx:
        ended_same = reconcile_purge_uses_for_boot(tx, current_boot_id=BOOT_1, now='2026-10-01T12:05:00Z')
    assert ended_same == 0
    sw_use_held = trim.sweep_purges(**env.sweep_kwargs())
    assert sw_use_held['planned'] == []
    assert (s_use, f'active_purge_use:{s_forker}:1') in sw_use_held['held']

    # Boot change reconciles ONLY boot_id mismatch -> ended_why='reboot', unblocking purge!
    env.set_boot_id(BOOT_2)
    res_after_boot = trim.purge_one(s_use, **env.sweep_kwargs())
    assert res_after_boot['ok'] is True and res_after_boot['outcome'] == 'purged'
    with env.store.read_snapshot() as snap:
        u_row = snap.read('SELECT state, ended_why FROM purge_uses WHERE use_id=?', (f'{s_forker}:1',))[0]
        assert u_row['state'] == 'ended' and u_row['ended_why'] == 'reboot'
    env.set_boot_id(BOOT_1)

    # D. Fact-7 shared-native sibling cohort: undrained sibling holds; conflicting transcript_paths hold;
    #    once S1 purges C_sib, S2 deletes ONLY S2.run_dir with why='native_already_purged_by:<S1>'.
    c_sib = _uuid(503)
    s_sib1 = 'agy-' + _uuid(514)
    s_sib2 = 'agy-' + _uuid(515)
    f_sib = env.create_neon_native(c_sib)
    rd_sib1 = env.host_state / 'antigravity' / _uuid(514)
    rd_sib2 = env.host_state / 'antigravity' / _uuid(515)
    rd_sib1.mkdir(parents=True)
    rd_sib2.mkdir(parents=True)
    scope_s1 = '/engine-room.slice/agy-514-g1.scope'
    scope_s2 = '/engine-room.slice/agy-515-g1.scope'
    env.set_scope_populated(scope_s1, 0)
    env.set_scope_populated(scope_s2, 0)

    env.insert_session(s_sib1, engine='antigravity', engine_session_id=c_sib,
                       transcript_path=str(f_sib['transcript']), run_dir=str(rd_sib1), run_scope=scope_s1,
                       generation=1, drained_generation=1)
    # s_sib2 starts with undrained generation (drained_generation=0 < 1) -> holds s_sib1!
    env.insert_session(s_sib2, engine='antigravity', engine_session_id=c_sib,
                       transcript_path=str(f_sib['transcript']), run_dir=str(rd_sib2), run_scope=scope_s2,
                       generation=1, drained_generation=0)
    env.close_via_x6(s_sib1)
    env.close_via_x6(s_sib2)

    hold_undrained = trim.purge_one(s_sib1, **env.sweep_kwargs())
    assert hold_undrained['ok'] is False and hold_undrained['reason'] == f'sibling_drain_not_observed:{s_sib2}'

    # Mark s_sib2 drained, then set mismatched transcript_path -> holds sibling_transcript_path_mismatch!
    with env.store.write('state') as tx:
        tx.execute("UPDATE sessions SET drained_generation=1, transcript_path='/other/path.jsonl' WHERE id=?", (s_sib2,))
    hold_mismatch = trim.purge_one(s_sib1, **env.sweep_kwargs())
    assert hold_mismatch['ok'] is False and hold_mismatch['reason'] == 'sibling_transcript_path_mismatch'

    # Align transcript_path -> s_sib1 purges native + rd_sib1; s_sib2 purges ONLY rd_sib2!
    with env.store.write('state') as tx:
        tx.execute('UPDATE sessions SET transcript_path=? WHERE id=?', (str(f_sib['transcript']), s_sib2))
    ok_s1 = trim.purge_one(s_sib1, **env.sweep_kwargs())
    assert ok_s1['ok'] is True and not f_sib['db'].exists() and not rd_sib1.exists() and rd_sib2.exists()
    ok_s2 = trim.purge_one(s_sib2, **env.sweep_kwargs())
    assert ok_s2['ok'] is True and not rd_sib2.exists()
    assert env.room.purge(s_sib2)['data']['why'] == f'native_already_purged_by:{s_sib1}'


# ------------------------------------------------------------------ 7. Carried Neon T2 re-capture after boot change


def test_carried_neon_t2_recapture_and_t1_unchanged_after_boot_change(env):
    env.set_cutover(BOOT_1)

    def seed_pre_c7_archive(sid: str, tpath: Path) -> None:
        raw = tpath.read_bytes()
        t1_turns = [{'seq': 0, 'role': 'user', 'ts': CREATED_MS, 'text': 'T1 pre-C7 prompt', 'id': 'step-1'}]
        body = history.compact(t1_turns).encode('utf-8')
        body_sha = hashlib.sha256(body).hexdigest()
        import zlib
        witness = json.dumps({
            'kind': 'antigravity-native',
            'execution': sid,
            'files': [{
                'path': str(tpath),
                'file_identity': [tpath.stat().st_ino, tpath.stat().st_dev],
                'offset': len(raw),
                'prefix_sha256': hashlib.sha256(raw).hexdigest(),
            }],
            'automation': {},
        }, sort_keys=True)
        akey = 'antigravity:' + sid
        env.con.execute(
            'INSERT INTO sessions (key,unit_key,backend,id,native_uuid,kind,created_at,models_json,levels_json,'
            'turns,turn_facts_json,source_json,raw_bytes,witness,body_sha256,body_bytes,archived_at,archive_version) '
            "VALUES (?,?, 'antigravity', ?, ?, 'session', ?, '[]', '[]', 1, '{}', '{}', ?, ?, ?, ?, 10, 5)",
            (
                akey, 'session:' + akey, sid, sid.removeprefix('agy-'), CREATED_MS,
                len(raw), witness, body_sha, len(zlib.compress(body)),
            ),
        )
        env.con.execute(
            "INSERT INTO bodies (key, codec, body) VALUES (?, 'zlib-json', ?)",
            (akey, zlib.compress(body)),
        )
        env.con.commit()

    # Row 1: T2 turn appended after T1 -> holds on cutover boot, re-captures T1+T2 & purges after reboot!
    c_t2 = _uuid(601)
    s_t2 = 'agy-' + _uuid(611)
    f_t2 = env.create_neon_native(c_t2, records=_neon_records('T1 pre-C7 prompt', 'T1 reply'))
    seed_pre_c7_archive(s_t2, f_t2['transcript'])
    # Append T2 turn on disk AFTER T1 capture!
    with f_t2['transcript'].open('ab') as fh:
        fh.write((json.dumps({
            'step_index': 3,
            'type': 'USER_INPUT',
            'source': 'USER_EXPLICIT',
            'created_at': '2026-10-01T12:10:00Z',
            'content': 'T2 turn appended before close',
        }) + '\n').encode('utf-8'))

    rd_t2 = env.host_state / 'antigravity' / _uuid(611)
    rd_t2.mkdir(parents=True)
    env.insert_session(s_t2, engine='antigravity', engine_session_id=c_t2, transcript_path=None,
                       run_dir=str(rd_t2), run_scope=None, boot_id=None, drained_generation=None)
    env.close_via_x6(s_t2)

    # Same boot as cutover -> holds carried_requires_reboot!
    same_boot = trim.purge_one(s_t2, **env.sweep_kwargs())
    assert same_boot['ok'] is False and same_boot['reason'] == 'carried_requires_reboot'
    assert f_t2['db'].exists()

    # Boot changes -> re-captures T2 turns under F_OFD_SETLK and purges cleanly!
    env.set_boot_id(BOOT_2)
    purged_t2 = trim.purge_one(s_t2, **env.sweep_kwargs())
    assert purged_t2['ok'] is True and purged_t2['outcome'] == 'purged'
    assert not f_t2['db'].exists() and not rd_t2.exists()
    assert f'carried_boot:{BOOT_1}->{BOOT_2}' in (env.room.purge(s_t2)['data']['why'] or '')
    _, turns_after = history.stored_turns(env.con, f'antigravity:{s_t2}')
    assert any('T2 turn appended before close' in t['text'] for t in turns_after)
    assert env.room.history_capture(s_t2)['data']['status'] == 'captured'

    # Row 2: Unchanged T1 file -> commits history_captures directly and purges cleanly after reboot.
    c_t1 = _uuid(602)
    s_t1 = 'agy-' + _uuid(612)
    f_t1 = env.create_neon_native(c_t1, records=_neon_records('T1 unchanged', 'T1 reply'))
    seed_pre_c7_archive(s_t1, f_t1['transcript'])
    env.insert_session(s_t1, engine='antigravity', engine_session_id=c_t1, transcript_path=None,
                       run_dir=None, run_scope=None, boot_id=None, drained_generation=None)
    env.close_via_x6(s_t1)
    purged_t1 = trim.purge_one(s_t1, **env.sweep_kwargs())
    assert purged_t1['ok'] is True and not f_t1['db'].exists()
    assert env.room.history_capture(s_t1)['data']['status'] == 'captured'

    # Row 3: Carried row with NO pre-C7 files[0] witness -> holds reduced_history_source_not_recorded.
    c_now = _uuid(603)
    s_now = 'agy-' + _uuid(613)
    f_now = env.create_neon_native(c_now)
    env.insert_session(s_now, engine='antigravity', engine_session_id=c_now, transcript_path=None,
                       run_dir=None, run_scope=None, boot_id=None, drained_generation=None)
    env.close_via_x6(s_now)
    held_now = trim.purge_one(s_now, **env.sweep_kwargs())
    assert held_now['ok'] is False and held_now['reason'] == 'reduced_history_source_not_recorded'
    assert f_now['db'].exists()


# ------------------------------------------------------------------ 8. Foreign plain delete (§3.9.5)


def test_foreign_plain_delete_claude_antigravity_opencode_refusals_and_list(env, tmp_path, monkeypatch):
    # Setup foreign Claude, foreign Antigravity, owned Antigravity + owned descendant, and foreign OpenCode.
    f_claude_uuid = _uuid(701)
    f_claude_target = f'foreign:claude:{f_claude_uuid}'
    f_claude_jsonl = _write_jsonl(env.claude_projects / 'orphan' / f'{f_claude_uuid}.jsonl', _claude_records())
    f_claude_sib = env.claude_projects / 'orphan' / f_claude_uuid / 'subagents' / 'agent-x.jsonl'
    _write_jsonl(f_claude_sib, _claude_records())

    f_agy_cid = _uuid(702)
    f_agy_target = f'foreign:antigravity:{f_agy_cid}'
    f_agy_files = env.create_neon_native(f_agy_cid)

    owned_agy_cid = _uuid(703)
    owned_agy_sid = 'agy-' + _uuid(713)
    owned_desc_cid = _uuid(704)
    env.create_neon_native(owned_agy_cid)
    env.create_neon_native(owned_desc_cid, parent_cid=owned_agy_cid)
    env.insert_session(owned_agy_sid, engine='antigravity', engine_session_id=owned_agy_cid)

    marked_agy_cid = _uuid(705)
    marked_agy_target = f'foreign:antigravity:{marked_agy_cid}'
    env.create_neon_native(marked_agy_cid)
    with env.store.write('mark') as tx:
        tx.execute(
            "INSERT INTO mark_marks (kind, subject, value, set_at) "
            "VALUES ('keep', ?, '1', 100.0)",
            (f'session:{marked_agy_target}',),
        )

    srv = _LocalOpenCodeServer(tmp_path / 'opencode-foreign')
    srv.start(monkeypatch)
    try:
        f_oc_id = 'ses_foreign_oc_1'
        f_oc_target = f'foreign:opencode:{f_oc_id}'
        srv.put_session(_oc_info(f_oc_id), _oc_messages('foc'))
        oc_sources = history.Sources(projects=env.claude_projects, opencode=oc_client, room=env.room)

        # 1. --foreign --list is pure read-only and writes ZERO rows to purges.
        listed_c = trim.list_foreign('claude', sources=oc_sources, room=env.room)
        assert [i['target'] for i in listed_c['items']] == [f_claude_target]
        listed_a = trim.list_foreign('antigravity', room=env.room, antigravity_root=env.agy_root)
        assert f_agy_target in {i['target'] for i in listed_a['items']}
        assert f'foreign:antigravity:{owned_agy_cid}' not in {i['target'] for i in listed_a['items']}
        listed_o = trim.list_foreign('opencode', room=env.room, opencode=oc_client)
        assert [i['target'] for i in listed_o['items']] == [f_oc_target]
        assert env.room.purges_active()['items'] == []

        # 2. Refusals: owned, descendant of owned, marked.
        assert trim.purge_one(f'foreign:antigravity:{owned_agy_cid}', **env.sweep_kwargs())['reason'] == f'target_is_owned:{owned_agy_cid}'
        assert trim.purge_one(f'foreign:antigravity:{owned_desc_cid}', **env.sweep_kwargs())['reason'] == f'target_is_descendant_of_owned:{owned_desc_cid}'
        assert trim.purge_one(marked_agy_target, **env.sweep_kwargs())['reason'].startswith('marked:keep:')

        # 3. Foreign Claude plain delete: direct unlink, zero .tar.gz, zero quarantine, archive_path=NULL.
        preview_c = trim.trim_one(
            f_claude_target, dry_run=True, print_report=False,
            **env.sweep_kwargs(), paths=[str(f_claude_jsonl)],
        )['purge']
        assert preview_c['ok'] is True and f_claude_jsonl.exists()
        assert env.room.purge(f_claude_target)['ok'] is False
        res_fc = trim.purge_one(f_claude_target, **env.sweep_kwargs(), paths=[str(f_claude_jsonl)])
        assert res_fc['ok'] is True and res_fc['outcome'] == 'purged'
        assert not f_claude_jsonl.exists() and not (env.claude_projects / 'orphan' / f_claude_uuid).exists()
        fc_row = env.room.purge(f_claude_target)['data']
        assert fc_row['state'] == 'purged' and fc_row['archive_path'] is None and fc_row['archive_sha256'] is None
        originals_dir = Path(env.settings.originals_dir)
        assert not originals_dir.exists() or not list(originals_dir.rglob(f'*{f_claude_uuid}*'))

        # 4. Foreign Antigravity plain delete (with optional --transcript-path capture): zero .tar.gz, hidden from list afterwards.
        preview_a = trim.trim_one(
            f_agy_target, dry_run=True, print_report=False, **env.sweep_kwargs(),
            transcript_path=str(f_agy_files['transcript']),
        )['purge']
        assert preview_a['ok'] is True and f_agy_files['db'].exists()
        assert env.room.history_capture(f_agy_target)['ok'] is False
        res_fa = trim.purge_one(
            f_agy_target,
            **env.sweep_kwargs(),
            transcript_path=str(f_agy_files['transcript']),
        )
        assert res_fa['ok'] is True and res_fa['outcome'] == 'purged'
        assert not f_agy_files['db'].exists() and not f_agy_files['brain'].exists()
        fa_row = env.room.purge(f_agy_target)['data']
        assert fa_row['state'] == 'purged' and fa_row['archive_path'] is None
        assert env.room.history_capture(f_agy_target)['data']['status'] == 'captured'
        # Index still has row in conversation_summaries.db, yet list_foreign hides already-purged absent Neon entry!
        listed_a_after = trim.list_foreign('antigravity', room=env.room, antigravity_root=env.agy_root)
        assert f_agy_target not in {i['target'] for i in listed_a_after['items']}

        # 5. Foreign OpenCode live API archive + delete.
        preview_o = trim.trim_one(
            f_oc_target, dry_run=True, print_report=False,
            **env.sweep_kwargs(sources=oc_sources, opencode=oc_client),
        )['purge']
        assert preview_o['ok'] is True and srv.get_session_record(f_oc_id) is not None
        assert env.room.purge(f_oc_target)['ok'] is False and srv.delete_log == []
        res_fo = trim.purge_one(f_oc_target, **env.sweep_kwargs(sources=oc_sources, opencode=oc_client))
        assert res_fo['ok'] is True and res_fo['outcome'] == 'purged'
        assert srv.get_session_record(f_oc_id) is None
        fo_row = env.room.purge(f_oc_target)['data']
        assert fo_row['state'] == 'purged' and fo_row['archive_path'] and Path(fo_row['archive_path']).is_file()
    finally:
        srv.stop()


# ------------------------------------------------------------------ 9. Crash recovery in 'deleting' (§3.9.6)


def test_crash_recovery_in_deleting_claude_antigravity_and_opencode(env, tmp_path, monkeypatch):
    # A. Claude row left in 'deleting' with one member already absent and transcript + run_dir still present.
    c_uuid = _uuid(801)
    c_sid = 'cc-' + c_uuid
    c_tpath = _write_jsonl(env.claude_projects / 'crash' / f'{c_uuid}.jsonl', _claude_records())
    c_sub = _write_jsonl(env.claude_projects / 'crash' / c_uuid / 'subagents' / 'agent-s1.jsonl', _claude_records())
    c_rd = env.host_state / c_uuid
    (c_rd / 'g000001').mkdir(parents=True)
    (c_rd / 'g000001' / 'prompt.md').write_text('crash prompt', encoding='utf-8')
    env.insert_session(c_sid, engine='claude', transcript_path=str(c_tpath), run_dir=str(c_rd))
    env.close_via_x6(c_sid)

    specs, chans, dirs = trim._collect_claude_files(str(c_tpath), str(c_rd), native_uuid=c_uuid)
    apath, asha, disk_entries, chan_entries = trim._build_claude_original(
        c_sid, {'generation': 1}, specs, runtime_channels=chans, con=env.con, settings=env.settings,
    )
    members_c = [e['path'] for e in disk_entries] + [e['path'] for e in chan_entries] + list(dirs)
    # Simulate crash halfway through unlink: subagent file already gone, main transcript & run_dir remain!
    c_sub.unlink()
    with env.store.write('purge') as tx:
        tx.execute(
            "UPDATE purges SET state='deleting', archive_path=?, archive_sha256=?, members_json=?, "
            "started_at='2026-10-01T12:00:00Z', started_by='job:oc-history-sweep' WHERE target=?",
            (str(apath), asha, trim._canonical_json(members_c), c_sid),
        )

    # B. Antigravity purge-only row left in 'deleting' with run_dir & brain already gone, .db/.wal/.shm/.pbtxt remaining.
    a_cid = _uuid(802)
    a_sid = 'agy-' + _uuid(812)
    a_files = env.create_neon_native(a_cid)
    a_rd = env.host_state / 'antigravity' / _uuid(812)
    a_rd.mkdir(parents=True)
    a_scope = '/engine-room.slice/agy-812-g1.scope'
    env.set_scope_populated(a_scope, 0)
    env.insert_session(a_sid, engine='antigravity', engine_session_id=a_cid,
                       transcript_path=str(a_files['transcript']), run_dir=str(a_rd), run_scope=a_scope)
    env.close_via_x6(a_sid)
    history.capture_neon(a_sid, source_path=a_files['transcript'], engine_session_id=a_cid,
                         con=env.con, settings=env.settings, room=env.room, store=env.store,
                         caller='job:oc-history-sweep')
    _, a_members = trim._neon_closure_members([a_cid], antigravity_root=env.agy_root, run_dir=str(a_rd))
    # Simulate crash after unlinking run_dir and brain, leaving ann, wal, shm, db!
    trim._safe_unlink_path(str(a_rd))
    trim._safe_unlink_path(str(a_files['brain']))
    with env.store.write('purge') as tx:
        tx.execute(
            "UPDATE purges SET state='deleting', archive_path=NULL, archive_sha256=NULL, members_json=?, "
            "started_at='2026-10-01T12:00:00Z', started_by='job:oc-history-sweep' WHERE target=?",
            (trim._canonical_json(a_members), a_sid),
        )

    # C. OpenCode row left in 'deleting' with child already 404 and root still present.
    srv = _LocalOpenCodeServer(tmp_path / 'opencode-crash')
    srv.start(monkeypatch)
    try:
        oc_root = 'ses_crash_root'
        oc_child = 'ses_crash_child'
        r_info, r_msgs = _oc_info(oc_root), _oc_messages('cr')
        c_info, c_msgs = _oc_info(oc_child, parent_id=oc_root), _oc_messages('cc')
        srv.put_session(r_info, r_msgs)  # child already deleted (returns 404)!
        env.insert_session(oc_root, engine='opencode')
        env.close_via_x6(oc_root)
        oc_apath, oc_asha, _ = trim._build_opencode_original(oc_root, r_info, r_msgs, con=env.con, settings=env.settings)
        oc_cpath, oc_csha, _ = trim._build_opencode_original(oc_child, c_info, c_msgs, con=env.con, settings=env.settings)
        oc_bindings = [
            {'id': oc_child, 'archive_path': str(oc_cpath), 'archive_sha256': oc_csha},
            {'id': oc_root, 'archive_path': str(oc_apath), 'archive_sha256': oc_asha},
        ]
        with env.store.write('purge') as tx:
            tx.execute(
                "UPDATE purges SET state='deleting', archive_path=?, archive_sha256=?, members_json=?, "
                "started_at='2026-10-01T12:00:00Z', started_by='job:oc-history-sweep' WHERE target=?",
                (str(oc_apath), oc_asha, trim._canonical_json(oc_bindings), oc_root),
            )

        oc_sources = history.Sources(projects=env.claude_projects, opencode=oc_client, room=env.room)
        sw = trim.sweep_purges(**env.sweep_kwargs(sources=oc_sources, opencode=oc_client))
        recovered_targets = {item['target'] for item in sw['recovered']}
        assert recovered_targets == {c_sid, a_sid, oc_root}
        assert sw['failures'] == []

        # Verify every row reached 'purged' with already_absent noted and zero members remaining!
        assert env.room.purge(c_sid)['data']['state'] == 'purged'
        assert 'already_absent:' in (env.room.purge(c_sid)['data']['why'] or '')
        assert not c_tpath.exists() and not c_rd.exists()

        assert env.room.purge(a_sid)['data']['state'] == 'purged'
        assert 'already_absent:2' in (env.room.purge(a_sid)['data']['why'] or '')
        assert not a_files['db'].exists() and not a_files['ann'].exists()

        assert env.room.purge(oc_root)['data']['state'] == 'purged'
        assert 'already_absent:' + oc_child in (env.room.purge(oc_root)['data']['why'] or '')
        assert srv.get_session_record(oc_root) is None
    finally:
        srv.stop()


# ------------------------------------------------------------------ 10. compact-month, CLI batch/modes, sweep blocking


def test_compact_month_guard_cli_batch_modes_and_sweep_blocking_attestation(env, tmp_path, monkeypatch, capsys):
    # A. compact-month over a real captured & swept month (2026-10): refuses until ALL owners are purged.
    c_cid = _uuid(901)
    n_sid = 'agy-' + _uuid(911)
    n_files = env.create_neon_native(c_cid)
    n_scope = '/engine-room.slice/agy-911-g1.scope'
    env.set_scope_populated(n_scope, 0)
    env.insert_session(n_sid, engine='antigravity', engine_session_id=c_cid,
                       transcript_path=str(n_files['transcript']), run_scope=n_scope, close_requested_at=None)

    history.capture_neon(n_sid, source_path=n_files['transcript'], engine_session_id=c_cid,
                         con=env.con, settings=env.settings, room=env.room, store=env.store,
                         caller='job:oc-history-sweep')
    assert history.export_archive(env.con, env.settings)['failures'] == []

    # Open session -> compact-month refuses.
    cm_open = history.compact_month('2026-10', con=env.con, settings=env.settings, room=env.room, store=env.store)
    assert cm_open['ok'] is False and cm_open['dropped'] == 0

    # Closed but still pending -> compact-month still refuses.
    env.close_via_x6(n_sid)
    cm_pending = history.compact_month('2026-10', con=env.con, settings=env.settings, room=env.room, store=env.store)
    assert cm_pending['ok'] is False and cm_pending['dropped'] == 0

    # Purge n_sid via real sweep -> re-export -> compact-month succeeds and drops bodies!
    sw1 = trim.sweep_purges(**env.sweep_kwargs())
    env.mark_notice(sw1['notice_key'], 'passed')
    sw2 = trim.sweep_purges(**env.sweep_kwargs())
    assert [p['target'] for p in sw2['purged']] == [n_sid]
    assert history.export_archive(env.con, env.settings)['failures'] == []

    cm_ok = history.compact_month(
        '2026-10', con=env.con, settings=env.settings, room=env.room, store=env.store,
        require_caller=True, env={'OPENCODE_SESSION_ID': env.caller_id},
    )
    assert cm_ok['ok'] is True and cm_ok['dropped'] == 1
    assert env.con.execute('SELECT count(*) FROM bodies WHERE key=?', (f'antigravity:{n_sid}',)).fetchone()[0] == 0

    # B. Explicit CLI --batch (one eligible + one held: held holds alone while eligible purges!).
    c_ok = _uuid(902)
    s_ok = 'agy-' + _uuid(912)
    f_ok = env.create_neon_native(c_ok)
    sc_ok = '/engine-room.slice/agy-912-g1.scope'
    env.set_scope_populated(sc_ok, 0)
    env.insert_session(s_ok, engine='antigravity', engine_session_id=c_ok,
                       transcript_path=str(f_ok['transcript']), run_scope=sc_ok)
    env.close_via_x6(s_ok)

    c_held = _uuid(903)
    s_held = 'agy-' + _uuid(913)
    f_held = env.create_neon_native(c_held)
    env.insert_session(s_held, engine='antigravity', engine_session_id=c_held,
                       transcript_path=None, run_scope=None)
    env.close_via_x6(s_held)

    batch_file = tmp_path / 'batch.txt'
    batch_file.write_text(f'# comment line\n{s_ok}\n{s_held}\n', encoding='utf-8')
    batch_res = trim.purge_batch(
        batch_file,
        **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}),
        require_caller=True,
    )
    assert batch_res['ok'] is False
    assert batch_res['purged'] == [s_ok]
    assert len(batch_res['held']) == 1 and batch_res['held'][0]['target'] == s_held
    assert not f_ok['db'].exists() and f_held['db'].exists()

    # CLI --list works read-only without caller identity; --batch without --apply fails cleanly.
    assert history.main(['purge', '--list']) == 0
    assert s_held in capsys.readouterr().out
    assert history.main(['purge', '--batch', str(batch_file)]) == 1
    assert '--apply' in capsys.readouterr().err

    # C. oc_history.sweep takes blocking=True strictly when attested as oc-history-sweep.service, else blocking=False.
    observed_flock_modes: list[int] = []
    real_flock = history.fcntl.flock

    def spy_flock(fd, op):
        if op != fcntl.LOCK_UN:
            observed_flock_modes.append(op)
        return real_flock(fd, op)

    monkeypatch.setattr(history.fcntl, 'flock', spy_flock)
    monkeypatch.setattr(history, 'archive', lambda *a, **kw: {
        'archived': 0, 'unchanged': 0, 'failed': 0, 'skipped': 0, 'written': [],
        'failures': [], 'source_failures': [], 'facts_error': [], 'incomplete': [],
        'deferred': [], 'unresolved': [], 'source_counts': {}, 'duration_seconds': 0.0,
    })
    monkeypatch.setattr(history, 'export_archive', lambda *a, **kw: {'exported': [], 'failures': []})

    # Attested oc-history-sweep.service -> blocking (no LOCK_NB bit).
    sweep_extra = env.sweep_kwargs(engine_store=env.store)
    sweep_extra.pop('con', None)
    sweep_extra.pop('settings', None)
    sweep_extra.pop('store', None)
    env.set_attested_unit('oc-history-sweep.service')
    observed_flock_modes.clear()
    history.sweep(env.con, env.settings, **sweep_extra)
    assert observed_flock_modes and all((m & fcntl.LOCK_NB) == 0 for m in observed_flock_modes[:2])

    # Attested interactive session -> non-blocking (LOCK_NB set).
    env.set_attested_unit(None)
    observed_flock_modes.clear()
    interactive_extra = {**sweep_extra, 'env': {'OPENCODE_SESSION_ID': env.caller_id}, 'require_caller': True}
    history.sweep(env.con, env.settings, **interactive_extra)
    assert observed_flock_modes and all((m & fcntl.LOCK_NB) != 0 for m in observed_flock_modes[:2])

    # Unattested caller -> refused loudly before acquiring lock or writing.
    from engine.identity import IdentityRefused
    with pytest.raises(IdentityRefused):
        history.sweep(env.con, env.settings, **{**sweep_extra, 'env': {}, 'require_caller': True})


def test_wo1_readonly_room_open_without_store_succeeds_in_purge_one_and_sweep_purges(env, tmp_path):
    """WO-1 (F24): passing real Room.open() (read_only=True) with store=None to sweep_purges
    and purge_one opens a dedicated writable Store instead of raising WriteRefused."""
    from engine.room import Room as RealRoom

    # 1. Seed a closed Claude session for sweep_purges (plan + purge) using real Room.open().
    native_sw = _uuid(901)
    sid_sw = 'cc-' + native_sw
    tpath_sw = _write_jsonl(env.claude_projects / 'wo1-sw' / f'{native_sw}.jsonl', _claude_records('wo1 sw'))
    env.insert_session(sid_sw, engine='claude', transcript_path=str(tpath_sw), run_dir=None)
    env.close_via_x6(sid_sw)

    # 2. Seed a second closed Claude session for explicit purge_one using real Room.open().
    native_one = _uuid(902)
    sid_one = 'cc-' + native_one
    tpath_one = _write_jsonl(env.claude_projects / 'wo1-one' / f'{native_one}.jsonl', _claude_records('wo1 one'))
    env.insert_session(sid_one, engine='claude', transcript_path=str(tpath_one), run_dir=None)
    env.close_via_x6(sid_one)

    ro_room = RealRoom.open()
    try:
        assert getattr(ro_room.store, 'read_only', False) is True
        # Explicit purge_one with read-only Room.open() and store=None
        res_one = trim.purge_one(
            sid_one,
            **env.sweep_kwargs(
                room=ro_room,
                store=None,
                env={'OPENCODE_SESSION_ID': env.caller_id},
            ),
            require_caller=True,
        )
        assert res_one['ok'] is True and res_one['outcome'] == 'purged'
        assert not tpath_one.exists()

        # Automatic sweep_purges with read-only Room.open() and store=None
        sw1 = trim.sweep_purges(**env.sweep_kwargs(room=ro_room, store=None))
        assert sw1['failures'] == []
        assert [p['target'] for p in sw1['planned']] == [sid_sw]
        assert sw1['notice_key'] is not None
        env.mark_notice(sw1['notice_key'], 'passed')

        sw2 = trim.sweep_purges(**env.sweep_kwargs(room=ro_room, store=None))
        assert sw2['failures'] == []
        assert [p['target'] for p in sw2['purged']] == [sid_sw]
        assert not tpath_sw.exists()
    finally:
        ro_room.store.close()


def test_wo2_cli_and_sweep_purges_require_i13_or_i3_attestation_before_writes_or_deletes(
    env, tmp_path, monkeypatch, capsys
):
    """WO-2 (F1): unattested CLI capture/archive/sweep/prune and wrong units refuse loudly (exit 1)
    with zero history_captures writes, zero purges transitions, and zero deletions; attested I-13
    units record job:oc-history-* and attested I-3 sessions record their session id."""
    from engine.identity import IdentityRefused

    _orig_sources = history.Sources
    monkeypatch.setattr(history, 'Sources', lambda *a, **kw: _orig_sources(
        env.claude_projects, opencode=_EmptyOpenCode(), room=kw.get('room')))
    monkeypatch.setattr(history, 'compact_facts', lambda *a, **kw: None)
    _orig_live_in_use = trim._claude_live_in_use
    monkeypatch.setattr(
        trim,
        '_claude_live_in_use',
        lambda *a, **kw: _orig_live_in_use(
            *a,
            **{
                **kw,
                'proc_root': kw.get('proc_root') or env.proc_root,
                'claude_sessions_dir': kw.get('claude_sessions_dir') or env.claude_sessions_dir,
                'tmp_root': kw.get('tmp_root') or env.tmp_root,
            },
        ),
    )

    # Seed one open Neon session (for capture/archive) and two closed Claude sessions:
    # one already 'planned' with 'passed' notice (Step 2) and one in 'deleting' (Step 1 recovery).
    neon_cid = _uuid(910)
    neon_sid = 'agy-' + _uuid(911)
    neon_files = env.create_neon_native(neon_cid)
    env.insert_session(
        neon_sid, engine='antigravity', engine_session_id=neon_cid,
        transcript_path=str(neon_files['transcript']), close_requested_at=None,
    )

    c_planned_native = _uuid(912)
    c_planned_sid = 'cc-' + c_planned_native
    c_planned_tpath = _write_jsonl(
        env.claude_projects / 'wo2-p' / f'{c_planned_native}.jsonl', _claude_records('wo2 planned'))
    env.insert_session(c_planned_sid, engine='claude', transcript_path=str(c_planned_tpath), run_dir=None)
    env.close_via_x6(c_planned_sid)

    # Plan c_planned_sid under attested sweep unit, then mark its notice passed.
    sw_plan = trim.sweep_purges(**env.sweep_kwargs())
    assert [p['target'] for p in sw_plan['planned']] == [c_planned_sid]
    env.mark_notice(sw_plan['notice_key'], 'passed')

    # Also seed a second closed Claude session left in 'deleting' for Step 1 recovery.
    c_del_native = _uuid(913)
    c_del_sid = 'cc-' + c_del_native
    c_del_tpath = _write_jsonl(
        env.claude_projects / 'wo2-d' / f'{c_del_native}.jsonl', _claude_records('wo2 deleting'))
    env.insert_session(c_del_sid, engine='claude', transcript_path=str(c_del_tpath), run_dir=None)
    env.close_via_x6(c_del_sid)
    del_specs, del_chans, del_dirs = trim._collect_claude_files(str(c_del_tpath), None, native_uuid=c_del_native)
    del_apath, del_asha, del_entries, _ = trim._build_claude_original(
        c_del_sid, {'generation': 1}, del_specs, runtime_channels=del_chans, con=env.con, settings=env.settings)
    with env.store.write('purge') as tx:
        tx.execute(
            "UPDATE purges SET state='deleting', archive_path=?, archive_sha256=?, members_json=?, "
            "started_at='2026-10-01T12:00:00Z', started_by='job:oc-history-sweep' WHERE target=?",
            (str(del_apath), del_asha, trim._canonical_json([e['path'] for e in del_entries] + del_dirs), c_del_sid),
        )

    # 1. Unattested terminal -> ALL four mutating CLIs + direct sweep_purges refuse with ZERO effects.
    env.set_attested_unit(None)
    for argv in (['capture'], ['archive'], ['sweep'], ['prune']):
        assert history.main(argv) == 1, f'unattested {argv} should fail'
        assert capsys.readouterr().err.strip()
    with pytest.raises(IdentityRefused):
        trim.sweep_purges(**env.sweep_kwargs(env={}))

    # 2. Wrong systemd unit -> refused loudly with ZERO effects.
    env.set_attested_unit('oc-archive-daily.service')
    for argv in (['capture'], ['archive'], ['sweep'], ['prune']):
        assert history.main(argv) == 1, f'wrong unit {argv} should fail'
        assert capsys.readouterr().err.strip()
    env.set_attested_unit('oc-history-sweep.service')
    assert history.main(['capture']) == 1
    assert history.main(['archive']) == 1
    capsys.readouterr()
    env.set_attested_unit('oc-history-capture.service')
    assert history.main(['sweep']) == 1
    assert history.main(['prune']) == 1
    capsys.readouterr()

    # Confirm ZERO history_captures writes, ZERO purges transitions, ZERO deletions happened.
    assert env.room.history_capture(neon_sid)['ok'] is False
    assert env.room.purge(c_planned_sid)['data']['state'] == 'planned'
    assert env.room.purge(c_del_sid)['data']['state'] == 'deleting'
    assert c_planned_tpath.exists() and c_del_tpath.exists()

    # 3. Attested I-13 job:oc-history-capture records recorded_by='job:oc-history-capture'.
    env.set_attested_unit('oc-history-capture.service')
    assert history.main(['capture']) == 0
    capsys.readouterr()
    hc_job = env.room.history_capture(neon_sid)
    assert hc_job['ok'] is True and hc_job['data']['recorded_by'] == 'job:oc-history-capture'

    # 4. Attested I-3 interactive session on archive/capture records its exact session id.
    env.set_attested_unit(None)
    monkeypatch.setenv('OPENCODE_SESSION_ID', env.caller_id)
    with neon_files['transcript'].open('ab') as fh:
        fh.write((json.dumps({
            'step_index': 3, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
            'created_at': '2026-10-01T12:01:00Z', 'content': 'Interactive turn',
        }) + '\n').encode())
    assert history.main(['archive']) == 0
    capsys.readouterr()
    hc_sess = env.room.history_capture(neon_sid)
    assert hc_sess['ok'] is True and hc_sess['data']['recorded_by'] == env.caller_id

    # 5. Attested I-3 interactive session on keyless prune executes Step 1 + Step 2 recording its session id.
    assert history.main(['prune']) == 0
    capsys.readouterr()
    assert env.room.purge(c_del_sid)['data']['state'] == 'purged'
    assert not c_del_tpath.exists()
    p_planned = env.room.purge(c_planned_sid)['data']
    assert p_planned['state'] == 'purged'
    assert p_planned['started_by'] == env.caller_id
    assert not c_planned_tpath.exists()

    # 6. Attested I-13 job:oc-history-sweep on sweep records job:oc-history-sweep in purges.started_by.
    monkeypatch.delenv('OPENCODE_SESSION_ID', raising=False)
    env.set_attested_unit('oc-history-sweep.service')
    c_job_native = _uuid(914)
    c_job_sid = 'cc-' + c_job_native
    c_job_tpath = _write_jsonl(
        env.claude_projects / 'wo2-job' / f'{c_job_native}.jsonl', _claude_records('wo2 job sweep'))
    env.insert_session(c_job_sid, engine='claude', transcript_path=str(c_job_tpath), run_dir=None)
    env.close_via_x6(c_job_sid)
    assert history.main(['sweep']) == 0
    capsys.readouterr()
    job_plan_row = env.room.purge(c_job_sid)['data']
    assert job_plan_row['state'] == 'planned'
    env.mark_notice(job_plan_row['plan_notice_key'], 'passed')
    assert history.main(['sweep']) == 0
    capsys.readouterr()
    job_purged_row = env.room.purge(c_job_sid)['data']
    assert job_purged_row['state'] == 'purged'
    assert job_purged_row['started_by'] == 'job:oc-history-sweep'
    assert not c_job_tpath.exists()


def test_wo5_fail_closed_topology_ownership_and_opencode_child_reads(env, tmp_path, monkeypatch):
    """WO-5 (F3): corrupt Neon index, non-not_found Room errors, ancestor HTTP errors, and malformed
    OpenCode children all raise PurgeHold with zero deletions."""
    # 1. Corrupt conversation_summaries.db holds both _neon_discover_closure and _neon_is_descendant_of_owned.
    corrupt_cid = _uuid(950)
    corrupt_sid = 'agy-' + _uuid(951)
    c_files = env.create_neon_native(corrupt_cid)
    c_scope = '/engine-room.slice/agy-951-g1.scope'
    env.set_scope_populated(c_scope, 0)
    env.insert_session(
        corrupt_sid, engine='antigravity', engine_session_id=corrupt_cid,
        transcript_path=str(c_files['transcript']), run_scope=c_scope,
    )
    env.close_via_x6(corrupt_sid)

    foreign_cid = _uuid(952)
    f_files = env.create_neon_native(foreign_cid)

    index_db = env.agy_root / 'conversation_summaries.db'
    index_db.write_bytes(b'not-a-valid-sqlite-database')

    # Rowed purge hits _neon_discover_closure -> holds with zero deletes.
    res_rowed_corrupt = trim.purge_one(
        corrupt_sid, **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}), require_caller=True,
    )
    assert res_rowed_corrupt['ok'] is False
    assert res_rowed_corrupt['reason'].startswith('neon_index_unreadable:')
    assert c_files['db'].exists()

    # Foreign purge hits _neon_is_descendant_of_owned -> holds with zero deletes.
    res_foreign_corrupt = trim.purge_one(
        f'foreign:antigravity:{foreign_cid}',
        **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}),
        require_caller=True,
    )
    assert res_foreign_corrupt['ok'] is False
    assert res_foreign_corrupt['reason'].startswith('neon_index_unreadable:')
    assert f_files['db'].exists()

    # Also prove missing-table OperationalError in a valid SQLite file raises PurgeHold (never breaks/returns False).
    index_db.unlink()
    con_bad = sqlite3.connect(index_db)
    con_bad.execute('CREATE TABLE unrelated (x INTEGER)')
    con_bad.commit()
    con_bad.close()
    with pytest.raises(trim.PurgeHold, match='neon_index_unreadable:'):
        trim._neon_discover_closure(corrupt_cid, antigravity_root=env.agy_root, room=env.room)
    with pytest.raises(trim.PurgeHold, match='neon_index_unreadable:'):
        trim._neon_is_descendant_of_owned(foreign_cid, antigravity_root=env.agy_root, room=env.room)

    # 2. Foreign OpenCode: non-not_found Room error on ancestor, HTTP error on ancestor,
    # non-not_found Room error on descendant, and malformed children in both collect & recheck.
    srv = _LocalOpenCodeServer(tmp_path / 'opencode-wo5')
    srv.start(monkeypatch)
    try:
        anc_id = 'ses_wo5_anc'
        f_root = 'ses_wo5_froot'
        f_child = 'ses_wo5_fchild'
        srv.put_session(_oc_info(anc_id), _oc_messages('anc'))
        srv.put_session(_oc_info(f_root, parent_id=anc_id), _oc_messages('fr'))
        srv.put_session(_oc_info(f_child, parent_id=f_root), _oc_messages('fc'))

        class _RoomFailOn:
            def __init__(self, inner, fail_sid):
                self._inner = inner
                self._fail_sid = fail_sid
                self.store = inner.store

            def session(self, sid, **kw):
                if sid == self._fail_sid:
                    return {'ok': False, 'error': {'code': 'store_unavailable', 'message': 'injected'}}
                return self._inner.session(sid, **kw)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        # 2a. Non-not_found Room error during ancestor walk -> holds, zero deletes.
        res_anc_room = trim.purge_one(
            f'foreign:opencode:{f_root}',
            **env.sweep_kwargs(room=_RoomFailOn(env.room, anc_id), opencode=oc_client,
                               env={'OPENCODE_SESSION_ID': env.caller_id}),
            require_caller=True,
        )
        assert res_anc_room['ok'] is False
        assert res_anc_room['reason'] == f'room_unreadable:session:{anc_id}'
        assert srv.delete_log == [] and srv.get_session_record(f_root) is not None

        # 2b. HTTP error reading ancestor during foreign walk -> holds, zero deletes.
        class _FailAncestorClient:
            def oc_session(self, sid):
                if sid == anc_id:
                    raise oc_client.OpenCodeError(500, 'injected ancestor failure')
                return oc_client.oc_session(sid)

            def __getattr__(self, name):
                return getattr(oc_client, name)

        res_anc_http = trim.purge_one(
            f'foreign:opencode:{f_root}',
            **env.sweep_kwargs(opencode=_FailAncestorClient(),
                               env={'OPENCODE_SESSION_ID': env.caller_id}),
            require_caller=True,
        )
        assert res_anc_http['ok'] is False
        assert res_anc_http['reason'].startswith(f'opencode_ancestor_unreadable:{anc_id}:')
        assert srv.delete_log == []

        # 2c. Non-not_found Room error on descendant ownership check -> holds, zero deletes.
        res_desc_room = trim.purge_one(
            f'foreign:opencode:{f_root}',
            **env.sweep_kwargs(room=_RoomFailOn(env.room, f_child), opencode=oc_client,
                               env={'OPENCODE_SESSION_ID': env.caller_id}),
            require_caller=True,
        )
        assert res_desc_room['ok'] is False
        assert res_desc_room['reason'] == f'room_unreadable:session:{f_child}'
        assert srv.delete_log == []

        # 2d. Non-not_found Room error in _verify_all_9_facts_in_tx for rowed OpenCode descendant -> holds.
        r_parent = 'ses_wo5_rparent'
        r_child = 'ses_wo5_rchild'
        srv.put_session(_oc_info(r_parent), _oc_messages('rp'))
        srv.put_session(_oc_info(r_child, parent_id=r_parent), _oc_messages('rc'))
        env.insert_session(r_parent, engine='opencode')
        env.close_via_x6(r_parent)
        res_tx_room = trim.purge_one(
            r_parent,
            **env.sweep_kwargs(room=_RoomFailOn(env.room, r_child), opencode=oc_client,
                               env={'OPENCODE_SESSION_ID': env.caller_id}),
            require_caller=True,
        )
        assert res_tx_room['ok'] is False
        assert res_tx_room['reason'] == f'room_unreadable:session:{r_child}'
        assert srv.delete_log == [] and srv.get_session_record(r_parent) is not None

        # 2e. Malformed OpenCode children in _opencode_collect_tree and _opencode_live_in_use_and_snapshot.
        class _MalformedCollectClient:
            def oc_children(self, sid):
                return [{'id': f_child}, {'id': ''}] if sid == f_root else []

            def __getattr__(self, name):
                return getattr(oc_client, name)

        with pytest.raises(trim.PurgeHold, match=f'opencode_children_malformed:{f_root}'):
            trim._opencode_collect_tree(f_root, _MalformedCollectClient())

        class _MalformedRecheckClient:
            def __init__(self):
                self.calls = 0

            def oc_children(self, sid):
                if sid == f_root:
                    self.calls += 1
                    if self.calls >= 2:
                        return [{'id': f_child}, 'bad-entry']
                return oc_client.oc_children(sid)

            def __getattr__(self, name):
                return getattr(oc_client, name)

        mal_client = _MalformedRecheckClient()
        pf, _, ch = trim._opencode_collect_tree(f_root, mal_client)
        with pytest.raises(trim.PurgeHold, match=f'opencode_children_malformed:{f_root}'):
            trim._opencode_live_in_use_and_snapshot(
                f_root, pf, ch, client=mal_client, require_history_verified=False,
            )
        assert srv.delete_log == []
    finally:
        srv.stop()


def test_wo6_opencode_deleting_recovery_verifies_live_and_unrowed_child_repurge_restore(env, tmp_path, monkeypatch):
    """WO-6 (F7, F10):
    (a) OpenCode crash-in-deleting recovery holds with zero DELETE when a remaining member gained a new turn
        or a new unrecorded child after tombstone, and succeeds once unchanged or 404 (rowed and foreign).
    (b) An OpenCode tree with an unrowed native child absent from archive.sqlite3 binds exact per-member
        (archive_path, archive_sha256) in purges.members_json across restore -> second purge (p-<nonce>/)
        -> second restore, restoring the second purge's exact verified child archive."""
    srv = _LocalOpenCodeServer(tmp_path / 'opencode-wo6')
    srv.start(monkeypatch)
    try:
        oc_sources = history.Sources(projects=env.claude_projects, opencode=oc_client, room=env.room)

        # (a1) Rowed crash-in-deleting: remaining root gains a new turn -> holds with zero DELETE, keeps archives.
        r1 = 'ses_wo6_rec_root'
        c1 = 'ses_wo6_rec_child'
        r1_info, r1_msgs = _oc_info(r1, updated=1_760_000_100_000), _oc_messages('r1')
        c1_info, c1_msgs = _oc_info(c1, parent_id=r1, updated=1_760_000_100_000), _oc_messages('c1')
        r1_ap, r1_sha, _ = trim._build_opencode_original(r1, r1_info, r1_msgs, con=env.con, settings=env.settings)
        c1_ap, c1_sha, _ = trim._build_opencode_original(c1, c1_info, c1_msgs, con=env.con, settings=env.settings)
        bindings_1 = [
            {'id': c1, 'archive_path': str(c1_ap), 'archive_sha256': c1_sha},
            {'id': r1, 'archive_path': str(r1_ap), 'archive_sha256': r1_sha},
        ]
        # Child is unchanged, root gained a new turn after tombstone!
        r1_mut_info = _oc_info(r1, updated=1_760_000_200_000)
        r1_mut_msgs = r1_msgs + [{'id': 'm_new', 'type': 'user', 'time': {'created': 1_760_000_200_000}, 'text': 'extra'}]
        srv.put_session(c1_info, c1_msgs)
        srv.put_session(r1_mut_info, r1_mut_msgs)
        env.insert_session(r1, engine='opencode')
        env.close_via_x6(r1)
        with env.store.write('purge') as tx:
            tx.execute(
                "UPDATE purges SET state='deleting', archive_path=?, archive_sha256=?, members_json=?, "
                "started_at='2026-10-01T12:00:00Z', started_by='job:oc-history-sweep' WHERE target=?",
                (str(r1_ap), r1_sha, trim._canonical_json(bindings_1), r1),
            )

        res_turn_hold = trim.purge_one(
            r1, **env.sweep_kwargs(sources=oc_sources, opencode=oc_client,
                                   env={'OPENCODE_SESSION_ID': env.caller_id}),
            require_caller=True,
        )
        assert res_turn_hold['ok'] is False
        assert res_turn_hold['reason'] == f'opencode_live_changed_since_archive:{r1}'
        assert srv.delete_log == []  # ZERO DELETE even on unchanged child c1!
        assert Path(r1_ap).is_file() and Path(c1_ap).is_file()
        assert env.room.purge(r1)['data']['state'] == 'deleting'

        # (a2) Restore original root turn, but add a new unrecorded child -> holds with zero DELETE!
        srv.put_session(r1_info, r1_msgs)
        extra_child = 'ses_wo6_unrecorded_kid'
        srv.put_session(_oc_info(extra_child, parent_id=r1), _oc_messages('extra'))
        res_kid_hold = trim.purge_one(
            r1, **env.sweep_kwargs(sources=oc_sources, opencode=oc_client,
                                   env={'OPENCODE_SESSION_ID': env.caller_id}),
            require_caller=True,
        )
        assert res_kid_hold['ok'] is False
        assert res_kid_hold['reason'] == f'opencode_unrecorded_child:{r1}:{extra_child}'
        assert srv.delete_log == []

        # (a3) Foreign crash-in-deleting also holds on unrecorded child with zero DELETE, then succeeds once clean.
        f1 = 'ses_wo6_f_rec'
        f1_info, f1_msgs = _oc_info(f1), _oc_messages('f1')
        f1_ap, f1_sha, _ = trim._build_opencode_original(f1, f1_info, f1_msgs, con=env.con, settings=env.settings)
        f1_bindings = [{'id': f1, 'archive_path': str(f1_ap), 'archive_sha256': f1_sha}]
        srv.put_session(f1_info, f1_msgs)
        f1_kid = 'ses_wo6_f_kid'
        srv.put_session(_oc_info(f1_kid, parent_id=f1), _oc_messages('fk'))
        with env.store.write('purge') as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, "
                "archive_path, archive_sha256, members_json, started_at, started_by) "
                "VALUES (?, 'opencode', ?, 'deleting', 0, ?, ?, ?, '2026-10-01T12:00:00Z', ?)",
                (f'foreign:opencode:{f1}', f1, str(f1_ap), f1_sha, trim._canonical_json(f1_bindings), env.caller_id),
            )
        res_f_hold = trim.purge_one(
            f'foreign:opencode:{f1}',
            **env.sweep_kwargs(sources=oc_sources, opencode=oc_client,
                               env={'OPENCODE_SESSION_ID': env.caller_id}),
            require_caller=True,
        )
        assert res_f_hold['ok'] is False
        assert res_f_hold['reason'] == f'opencode_unrecorded_child:{f1}:{f1_kid}'
        assert srv.delete_log == []

        # Remove unrecorded children -> both rowed and foreign recoveries succeed cleanly!
        srv._session_file(extra_child).unlink()
        srv._session_file(f1_kid).unlink()
        res_r1_ok = trim.purge_one(
            r1, **env.sweep_kwargs(sources=oc_sources, opencode=oc_client,
                                   env={'OPENCODE_SESSION_ID': env.caller_id}),
            require_caller=True,
        )
        assert res_r1_ok['ok'] is True and res_r1_ok['outcome'] == 'purged'
        assert srv.get_session_record(c1) is None and srv.get_session_record(r1) is None
        res_f1_ok = trim.purge_one(
            f'foreign:opencode:{f1}',
            **env.sweep_kwargs(sources=oc_sources, opencode=oc_client,
                               env={'OPENCODE_SESSION_ID': env.caller_id}),
            require_caller=True,
        )
        assert res_f1_ok['ok'] is True and res_f1_ok['outcome'] == 'purged'
        assert srv.get_session_record(f1) is None

        # (b) Unrowed native child ABSENT from archive.sqlite3: purge 1 -> restore 1 -> mutate child ->
        # purge 2 (stages into p-<nonce>/) -> restore 2 restores the SECOND purge's exact verified child archive!
        p_id = 'ses_wo6_parent'
        k_id = 'ses_wo6_unrowed_child'
        p_info = _oc_info(p_id, updated=1_760_000_100_000)
        p_msgs = _oc_messages('p1')
        k_info_v1 = _oc_info(k_id, parent_id=p_id, updated=1_760_000_100_000)
        k_msgs_v1 = [
            {'id': 'k_m1', 'type': 'user', 'time': {'created': 1_760_000_000_000}, 'text': 'child v1'},
            {'id': 'k_m2', 'type': 'assistant', 'time': {'created': 1_760_000_005_000, 'completed': 1_760_000_010_000},
             'text': 'child reply v1'},
        ]
        srv.put_session(p_info, p_msgs)
        srv.put_session(k_info_v1, k_msgs_v1)
        env.insert_session(p_id, engine='opencode')
        env.close_via_x6(p_id)
        # Confirm child has neither a Room session row nor an archive.sqlite3 row!
        assert env.room.session(k_id, live=False)['error']['code'] == 'not_found'
        assert env.con.execute('SELECT 1 FROM sessions WHERE key=?', (f'opencode:{k_id}',)).fetchone() is None

        # Purge 1
        p1 = trim.purge_one(
            p_id, **env.sweep_kwargs(sources=oc_sources, opencode=oc_client,
                                     env={'OPENCODE_SESSION_ID': env.caller_id}),
            require_caller=True,
        )
        assert p1['ok'] is True and p1['outcome'] == 'purged'
        prow_1 = env.room.purge(p_id)['data']
        bindings_p1 = json.loads(prow_1['members_json'])
        assert [b['id'] for b in bindings_p1] == [k_id, p_id]
        k_apath_1 = bindings_p1[0]['archive_path']
        k_sha_1 = bindings_p1[0]['archive_sha256']
        assert Path(k_apath_1).is_file() and k_sha_1

        # Restore 1 (child absent from archive.sqlite3!)
        rest_1 = trim.restore_purged(
            p_id, con=env.con, settings=env.settings, sources=oc_sources,
            room=env.room, store=env.store, env={'OPENCODE_SESSION_ID': env.caller_id},
            require_caller=True,
        )
        assert [c['outcome'] for c in rest_1['conversations']] == ['restored', 'restored']
        assert srv.get_session_record(k_id)['messages'] == k_msgs_v1

        # Mutate the unrowed child with v2 turn, then Purge 2 -> must publish into p-<nonce>/!
        k_info_v2 = _oc_info(k_id, parent_id=p_id, updated=1_760_000_300_000)
        k_msgs_v2 = k_msgs_v1 + [
            {'id': 'k_m3', 'type': 'user', 'time': {'created': 1_760_000_250_000}, 'text': 'child v2 turn'},
            {'id': 'k_m4', 'type': 'assistant', 'time': {'created': 1_760_000_260_000, 'completed': 1_760_000_300_000},
             'text': 'child reply v2'},
        ]
        srv.put_session(k_info_v2, k_msgs_v2)

        p2 = trim.purge_one(
            p_id, **env.sweep_kwargs(sources=oc_sources, opencode=oc_client,
                                     env={'OPENCODE_SESSION_ID': env.caller_id}),
            require_caller=True,
        )
        assert p2['ok'] is True and p2['outcome'] == 'purged'
        prow_2 = env.room.purge(p_id)['data']
        bindings_p2 = json.loads(prow_2['members_json'])
        k_apath_2 = bindings_p2[0]['archive_path']
        k_sha_2 = bindings_p2[0]['archive_sha256']
        assert k_apath_2 != k_apath_1 and '/p-' in k_apath_2
        assert k_sha_2 != k_sha_1 and Path(k_apath_2).is_file()

        # Restore 2 MUST restore v2 (from k_apath_2 in p-<nonce>/), NOT v1 from canonical path!
        rest_2 = trim.restore_purged(
            p_id, con=env.con, settings=env.settings, sources=oc_sources,
            room=env.room, store=env.store, env={'OPENCODE_SESSION_ID': env.caller_id},
            require_caller=True,
        )
        assert [c['outcome'] for c in rest_2['conversations']] == ['restored', 'restored']
        assert srv.get_session_record(k_id)['messages'] == k_msgs_v2
    finally:
        srv.stop()


def test_wo7_post_effect_hold_preserves_deleting_tombstone_and_x12_fence(env, monkeypatch):
    """WO-7 (F8): a Claude hold after unlinking one member leaves purges.state='deleting' (not withdrawn)
    with archive bindings and X12 fence intact, and a subsequent sweep recovers it to 'purged'."""
    from engine.purge import fillers as purge_fillers
    from engine.state import StateRefused

    c_uuid = _uuid(960)
    c_sid = 'cc-' + c_uuid
    c_tpath = _write_jsonl(env.claude_projects / 'wo7' / f'{c_uuid}.jsonl', _claude_records('wo7 main'))
    c_sub = _write_jsonl(env.claude_projects / 'wo7' / c_uuid / 'subagents' / 'agent-s1.jsonl', _claude_records('wo7 sub'))
    orig_sub_bytes = c_sub.read_bytes()
    env.insert_session(c_sid, engine='claude', transcript_path=str(c_tpath), run_dir=None)
    env.close_via_x6(c_sid)

    # Sweep 1 plans c_sid; mark notice passed.
    sw1 = trim.sweep_purges(**env.sweep_kwargs())
    assert [p['target'] for p in sw1['planned']] == [c_sid]
    env.mark_notice(sw1['notice_key'], 'passed')

    # Inject a post-first-unlink change on c_sub right after c_tpath is unlinked!
    real_unlink = os.unlink
    mutated = {'done': False}

    def mutate_after_first_unlink(path):
        real_unlink(path)
        if not mutated['done'] and str(path) == str(c_tpath):
            mutated['done'] = True
            c_sub.write_bytes(orig_sub_bytes + b'{"type":"user","uuid":"late"}\n')

    monkeypatch.setattr(trim.os, 'unlink', mutate_after_first_unlink)
    sw2 = trim.sweep_purges(**env.sweep_kwargs())
    monkeypatch.setattr(trim.os, 'unlink', real_unlink)

    assert sw2['purged'] == []
    assert sw2['withdrawn'] == []
    assert any(t == c_sid for t, _ in sw2['held'])
    assert not c_tpath.exists() and c_sub.exists()

    # Row MUST remain in 'deleting' with archive_path, archive_sha256, and members_json intact.
    prow = env.room.purge(c_sid)['data']
    assert prow['state'] == 'deleting'
    assert prow['archive_path'] and Path(prow['archive_path']).is_file()
    assert prow['archive_sha256'] and prow['members_json']

    # X12 fence MUST still refuse concurrent operations on c_sid!
    with env.store.write('purge') as tx:
        with pytest.raises(StateRefused, match='purge_in_progress'):
            purge_fillers.on_purge_fence(tx, phase='session_fence', session=c_sid)

    # Once the hold clears (c_sub matches archived bytes again), Step-1 recovery completes cleanly to 'purged'!
    c_sub.write_bytes(orig_sub_bytes)
    sw3 = trim.sweep_purges(**env.sweep_kwargs())
    assert [r['target'] for r in sw3['recovered']] == [c_sid]
    assert env.room.purge(c_sid)['data']['state'] == 'purged'
    assert not c_sub.exists()


def test_wo8_rowed_opencode_descendants_must_pass_all_facts_and_exact_cas(env, tmp_path, monkeypatch):
    """WO-8 (F13): rowed OpenCode descendants must pass all §3.9.2 facts including own planned+passed
    notice on automatic sweeps, never deleting/purged on explicit apply, with exact state CAS."""
    srv = _LocalOpenCodeServer(tmp_path / 'opencode-wo8')
    srv.start(monkeypatch)
    try:
        parent_id = 'ses_wo8_parent'
        child_id = 'ses_wo8_parent_child'
        p_info, p_msgs = _oc_info(parent_id), _oc_messages('w8p')
        c_info, c_msgs = _oc_info(child_id, parent_id=parent_id), _oc_messages('w8c')
        srv.put_session(p_info, p_msgs)
        srv.put_session(c_info, c_msgs)

        env.insert_session(parent_id, engine='opencode')
        env.insert_session(child_id, engine='opencode')
        env.close_via_x6(parent_id)
        env.close_via_x6(child_id)

        oc_sources = history.Sources(projects=env.claude_projects, opencode=oc_client, room=env.room)
        cap = history.archive(env.con, history.Selection(), sources=oc_sources, room=env.room, settings=env.settings)
        assert cap['failed'] == 0 and cap['archived'] == 2

        # Helper to set parent planned with a fresh 'passed' notice key.
        from engine.msg.store import Mail
        mail = Mail(env.store)

        def _plan_target(tgt: str, nkey: str, *, notice_state: str = 'passed') -> None:
            with env.store.write(('purge', 'state')) as tx:
                tx.execute(
                    "UPDATE purges SET state='planned', planned_at='2026-10-02T00:00:00Z', "
                    "plan_count=plan_count+1, plan_notice_key=?, ended_at=NULL, why=NULL "
                    "WHERE target=?",
                    (nkey, tgt),
                )
                mail.send(
                    kind='notice',
                    to='role:inbox',
                    key=nkey,
                    body=f'plan notice for {tgt}',
                    delivery='steer',
                    wake='now',
                    attested_actor=False,
                    env={'OPENCODE_SESSION_ID': env.caller_id},
                    tx=tx,
                )
            if notice_state != 'waiting':
                env.mark_notice(nkey, notice_state)

        kwargs = env.sweep_kwargs(sources=oc_sources, opencode=oc_client)

        # 1. Child in 'pending', 'withdrawn', 'plan_returned', or 'restored' MUST block automatic parent purge.
        for bad_state in ('pending', 'withdrawn', 'plan_returned', 'restored'):
            _plan_target(parent_id, f'wo8-p-{bad_state}', notice_state='passed')
            with env.store.write('purge') as tx:
                tx.execute(
                    "UPDATE purges SET state=?, plan_notice_key=NULL, ended_at=NULL, why=NULL "
                    "WHERE target=?",
                    (bad_state, child_id),
                )
            sw = trim.sweep_purges(**kwargs)
            assert sw['purged'] == []
            assert any(
                w['target'] == parent_id and f'descendant_state:{child_id}:{bad_state}' in w['why']
                for w in sw['withdrawn']
            ), (bad_state, sw)
            assert srv.delete_log == []
            assert srv.get_session_record(parent_id) is not None
            assert srv.get_session_record(child_id) is not None
            if bad_state in ('plan_returned', 'restored'):
                assert env.room.purge(child_id)['data']['state'] == bad_state

        # 2. Child 'planned' with its OWN notice still 'waiting' MUST block automatic parent purge.
        _plan_target(parent_id, 'wo8-p-child-wait', notice_state='passed')
        _plan_target(child_id, 'wo8-c-wait', notice_state='waiting')
        sw_wait = trim.sweep_purges(**kwargs)
        assert sw_wait['purged'] == []
        assert any(
            w['target'] == parent_id and f'descendant_plan_notice_state:{child_id}:waiting' in w['why']
            for w in sw_wait['withdrawn']
        ), sw_wait
        assert srv.delete_log == []

        # 3. Child in 'deleting' MUST block both automatic and explicit parent purges.
        _plan_target(parent_id, 'wo8-p-child-del', notice_state='passed')
        with env.store.write('purge') as tx:
            tx.execute(
                "UPDATE purges SET state='deleting', plan_notice_key=NULL, members_json='[]', "
                "started_at='2026-10-02T00:00:00Z', started_by='job:oc-history-sweep' "
                "WHERE target=?",
                (child_id,),
            )
        exec_kwargs = env.sweep_kwargs(sources=oc_sources, opencode=oc_client, exports=history.ExportIndex(env.settings))
        exec_kwargs.pop('env', None)
        with pytest.raises(trim.PurgeHold, match=f'descendant_deleting:{child_id}'):
            trim._execute_rowed_purge(
                parent_id, expected_states=('planned',), automatic=True, caller=env.caller_id, **exec_kwargs,
            )
        explicit_del = trim.purge_one(parent_id, **kwargs)
        assert explicit_del['ok'] is False and explicit_del['reason'] == f'descendant_deleting:{child_id}'
        assert srv.delete_log == []

        # 4. Explicit purge_one refuses when rowed child is already 'purged'.
        with env.store.write('purge') as tx:
            tx.execute(
                "UPDATE purges SET state='purged', plan_notice_key=NULL, members_json='[]', "
                "ended_at='2026-10-02T00:00:00Z' WHERE target=?",
                (child_id,),
            )
        explicit_purged = trim.purge_one(parent_id, **kwargs)
        assert explicit_purged['ok'] is False and explicit_purged['reason'] == f'descendant_already_purged:{child_id}'
        assert srv.delete_log == []

        # 5. Exact state CAS failure on descendant rolls back parent AND cleans up staged archives.
        _plan_target(parent_id, 'wo8-p-cas', notice_state='passed')
        _plan_target(child_id, 'wo8-c-cas', notice_state='passed')
        orig_verify = trim._verify_all_9_facts_in_tx

        def _tamper_descendant_expected_state(*args, **vkwargs):
            res = orig_verify(*args, **vkwargs)
            vd = vkwargs.get('verified_descendants')
            if isinstance(vd, dict) and child_id in vd:
                vd[child_id] = 'withdrawn'  # force exact CAS miss on child UPDATE
            return res

        monkeypatch.setattr(trim, '_verify_all_9_facts_in_tx', _tamper_descendant_expected_state)
        originals_before = sorted(Path(env.settings.originals_dir).rglob('*.tar.gz')) if Path(env.settings.originals_dir).exists() else []
        with pytest.raises(trim.PurgeHold, match='cas_lost'):
            trim._execute_rowed_purge(
                parent_id, expected_states=('planned',), automatic=True, caller=env.caller_id, **exec_kwargs,
            )
        monkeypatch.setattr(trim, '_verify_all_9_facts_in_tx', orig_verify)
        assert env.room.purge(parent_id)['data']['state'] == 'planned'
        assert env.room.purge(child_id)['data']['state'] == 'planned'
        originals_after = sorted(Path(env.settings.originals_dir).rglob('*.tar.gz')) if Path(env.settings.originals_dir).exists() else []
        assert originals_after == originals_before

        # 6. Both parent and child 'planned' with 'passed' notices -> automatic sweep succeeds leaves-first!
        sw_ok = trim.sweep_purges(**kwargs)
        assert any(p['target'] == parent_id for p in sw_ok['purged'])
        assert srv.delete_log == [child_id, parent_id]
        assert env.room.purge(parent_id)['data']['state'] == 'purged'
        assert env.room.purge(child_id)['data']['state'] == 'purged'
    finally:
        srv.stop()


def test_wo9_late_neon_engine_session_id_copied_once_from_null_into_purges_and_x12(env, monkeypatch):
    """WO-9 (F4): late Neon sessions.engine_session_id is copied once-from-NULL into purges
    inside planning and tombstoning BEGIN IMMEDIATE transactions, making Room.purges_by_native
    and X12 purge_in_progress see the tombstone; non-null mismatches refuse loudly."""
    from engine.purge import fillers as purge_fillers
    from engine.state import StateRefused

    # A. Planning path: close with engine_session_id=NULL -> X6 inserts NULL -> record C -> Step 3 copies C.
    c_plan = _uuid(970)
    sid_plan = 'agy-' + _uuid(971)
    files_plan = env.create_neon_native(c_plan)
    rd_plan = env.host_state / 'antigravity' / _uuid(971)
    rd_plan.mkdir(parents=True, exist_ok=True)
    scope_plan = '/engine-room.slice/agy-971-g1.scope'
    env.set_scope_populated(scope_plan, 0)
    env.insert_session(
        sid_plan, engine='antigravity', engine_session_id=None,
        transcript_path=str(files_plan['transcript']), run_dir=str(rd_plan), run_scope=scope_plan,
    )
    env.close_via_x6(sid_plan)
    assert env.room.purge(sid_plan)['data']['engine_session_id'] is None

    # Late session/new records c_plan on sessions.engine_session_id while purges still holds NULL.
    with env.store.write('state') as tx:
        tx.execute("UPDATE sessions SET engine_session_id=? WHERE id=?", (c_plan, sid_plan))
    assert env.room.purges_by_native('antigravity', c_plan)['items'] == []

    sw_plan = trim.sweep_purges(**env.sweep_kwargs())
    assert [p['target'] for p in sw_plan['planned']] == [sid_plan]
    prow_plan = env.room.purge(sid_plan)['data']
    assert prow_plan['state'] == 'planned'
    assert prow_plan['engine_session_id'] == c_plan
    assert [p['target'] for p in env.room.purges_by_native('antigravity', c_plan)['items']] == [sid_plan]

    # B. Direct tombstoning path (pending -> deleting via purge_one) + live X12 fence during deleting!
    c_tomb = _uuid(972)
    sid_tomb = 'agy-' + _uuid(973)
    sib_tomb = 'agy-' + _uuid(974)
    files_tomb = env.create_neon_native(c_tomb)
    rd_tomb = env.host_state / 'antigravity' / _uuid(973)
    rd_tomb.mkdir(parents=True, exist_ok=True)
    scope_tomb = '/engine-room.slice/agy-973-g1.scope'
    env.set_scope_populated(scope_tomb, 0)
    env.insert_session(
        sid_tomb, engine='antigravity', engine_session_id=None,
        transcript_path=str(files_tomb['transcript']), run_dir=str(rd_tomb), run_scope=scope_tomb,
    )
    env.close_via_x6(sid_tomb)
    assert env.room.purge(sid_tomb)['data']['engine_session_id'] is None

    # Record late c_tomb on sessions.engine_session_id (and a closed sibling sharing c_tomb).
    with env.store.write('state') as tx:
        tx.execute("UPDATE sessions SET engine_session_id=? WHERE id=?", (c_tomb, sid_tomb))
    scope_sib = '/engine-room.slice/agy-974-g1.scope'
    env.set_scope_populated(scope_sib, 0)
    env.insert_session(
        sib_tomb, engine='antigravity', engine_session_id=c_tomb,
        transcript_path=str(files_tomb['transcript']), run_dir=None, run_scope=scope_sib,
    )
    env.close_via_x6(sib_tomb)

    fence_checked = {'called': False}
    real_unlink = trim._neon_unlink_ordered

    def _assert_deleting_fence(ordered_paths):
        fence_checked['called'] = True
        drow = env.room.purge(sid_tomb)['data']
        assert drow['state'] == 'deleting'
        assert drow['engine_session_id'] == c_tomb
        by_native = env.room.purges_by_native('antigravity', c_tomb)['items']
        assert any(p['target'] == sid_tomb and p['state'] == 'deleting' for p in by_native)
        with env.store.write('purge') as tx:
            # Concurrent fork/load on C (pre_effect) -> purge_in_progress
            with pytest.raises(StateRefused, match='purge_in_progress'):
                purge_fillers.on_purge_fence(
                    tx, phase='pre_effect', engine='antigravity', source=c_tomb, start_key='wo9-fork-1',
                )
            # Concurrent start on C -> purge_in_progress
            with pytest.raises(StateRefused, match='purge_in_progress'):
                purge_fillers.on_purge_fence(
                    tx, phase='start', session='agy-' + _uuid(975), engine='antigravity',
                    source=c_tomb, generation=1,
                )
            # Concurrent mark/action on sibling sharing C (session_fence) -> purge_in_progress
            with pytest.raises(StateRefused, match='purge_in_progress'):
                purge_fillers.on_purge_fence(tx, phase='session_fence', session=sib_tomb)
        return real_unlink(ordered_paths)

    monkeypatch.setattr(trim, '_neon_unlink_ordered', _assert_deleting_fence)
    res_tomb = trim.purge_one(sid_tomb, **env.sweep_kwargs())
    monkeypatch.setattr(trim, '_neon_unlink_ordered', real_unlink)
    assert fence_checked['called'] is True
    assert res_tomb['ok'] is True and res_tomb['outcome'] == 'purged'
    assert env.room.purge(sid_tomb)['data']['engine_session_id'] == c_tomb

    # C. Non-null purges.engine_session_id differing from sessions.engine_session_id refuses loudly on plan AND tombstone!
    c_old = _uuid(976)
    c_new = _uuid(977)
    sid_bad = 'agy-' + _uuid(978)
    files_bad = env.create_neon_native(c_new)
    scope_bad = '/engine-room.slice/agy-978-g1.scope'
    env.set_scope_populated(scope_bad, 0)
    env.insert_session(
        sid_bad, engine='antigravity', engine_session_id=c_old,
        transcript_path=str(files_bad['transcript']), run_dir=None, run_scope=scope_bad,
    )
    env.close_via_x6(sid_bad)
    assert env.room.purge(sid_bad)['data']['engine_session_id'] == c_old
    with env.store.write('state') as tx:
        tx.execute("UPDATE sessions SET engine_session_id=? WHERE id=?", (c_new, sid_bad))

    sw_bad = trim.sweep_purges(**env.sweep_kwargs())
    assert all(p['target'] != sid_bad for p in sw_bad['planned'])
    assert any(t == sid_bad and 'purge_engine_session_id_mismatch:' in r for t, r in sw_bad['held'])
    assert env.room.purge(sid_bad)['data']['state'] == 'pending'
    assert env.room.purge(sid_bad)['data']['engine_session_id'] == c_old

    res_bad = trim.purge_one(sid_bad, **env.sweep_kwargs())
    assert res_bad['ok'] is False and res_bad['reason'].startswith('purge_engine_session_id_mismatch:')
    assert env.room.purge(sid_bad)['data']['engine_session_id'] == c_old
    assert files_bad['db'].exists()


def test_wo10_run_dir_only_neon_sibling_deleting_recovery_sweep_and_explicit(env, monkeypatch):
    """WO-10 (F11): interrupted run-dir-only Neon sibling recovery (no history_captures row)
    completes cleanly in both Step-1 sweep_purges and explicit purge_one, while a deleting row
    with native paths still demands history_captures."""
    c0 = _uuid(980)
    sib_a = 'agy-' + _uuid(981)
    sib_b1 = 'agy-' + _uuid(982)
    sib_b2 = 'agy-' + _uuid(983)
    sib_b3 = 'agy-' + _uuid(984)

    files_c0 = env.create_neon_native(c0)
    rd_a = env.host_state / 'antigravity' / _uuid(981)
    rd_b1 = env.host_state / 'antigravity' / _uuid(982)
    rd_b2 = env.host_state / 'antigravity' / _uuid(983)
    for rd in (rd_a, rd_b1, rd_b2):
        (rd / 'g000001').mkdir(parents=True, exist_ok=True)
        (rd / 'g000001' / 'stdout.bin').write_bytes(b'neon-run')

    for sid, tpath, rd, idx in (
        (sib_a, str(files_c0['transcript']), str(rd_a), 981),
        (sib_b1, None, str(rd_b1), 982),
        (sib_b2, None, str(rd_b2), 983),
        (sib_b3, None, None, 984),
    ):
        scope = f'/engine-room.slice/agy-{idx}-g1.scope'
        env.set_scope_populated(scope, 0)
        env.insert_session(
            sid, engine='antigravity', engine_session_id=c0,
            transcript_path=tpath, run_dir=rd, run_scope=scope,
        )
        env.close_via_x6(sid)

    # Sibling A purges shared native C0 cleanly.
    res_a = trim.purge_one(sib_a, **env.sweep_kwargs())
    assert res_a['ok'] is True and res_a['outcome'] == 'purged'
    assert env.room.purge(sib_a)['data']['state'] == 'purged'
    assert not files_c0['db'].exists()

    # Simulate crash right after Sibling B1's native_already_purged 'deleting' commit (zero history_captures for B1).
    real_unlink = trim._neon_unlink_ordered

    def _crash_after_deleting(ordered_paths):
        raise RuntimeError('simulated_crash_after_deleting_tombstone')

    monkeypatch.setattr(trim, '_neon_unlink_ordered', _crash_after_deleting)
    with pytest.raises(RuntimeError, match='simulated_crash_after_deleting_tombstone'):
        trim.purge_one(sib_b1, **env.sweep_kwargs())
    monkeypatch.setattr(trim, '_neon_unlink_ordered', real_unlink)

    assert env.room.purge(sib_b1)['data']['state'] == 'deleting'
    assert env.room.history_capture(sib_b1)['ok'] is False
    assert rd_b1.exists()

    # Step-1 sweep_purges recovery finishes B1 cleanly to 'purged' and deletes rd_b1.
    sw_rec = trim.sweep_purges(**env.sweep_kwargs())
    assert [r['target'] for r in sw_rec['recovered']] == [sib_b1]
    assert sw_rec['failures'] == []
    b1_row = env.room.purge(sib_b1)['data']
    assert b1_row['state'] == 'purged'
    assert b1_row['why'] == f'native_already_purged_by:{sib_a}'
    assert not rd_b1.exists()

    # Sibling B2: simulate crash after rd_b2 was already removed -> explicit purge_one(B2) finishes cleanly.
    monkeypatch.setattr(trim, '_neon_unlink_ordered', _crash_after_deleting)
    with pytest.raises(RuntimeError, match='simulated_crash_after_deleting_tombstone'):
        trim.purge_one(sib_b2, **env.sweep_kwargs())
    monkeypatch.setattr(trim, '_neon_unlink_ordered', real_unlink)
    trim._safe_unlink_path(str(rd_b2))
    assert env.room.purge(sib_b2)['data']['state'] == 'deleting'
    assert env.room.history_capture(sib_b2)['ok'] is False

    res_b2 = trim.purge_one(sib_b2, **env.sweep_kwargs())
    assert res_b2['ok'] is True and res_b2['outcome'] == 'purged'
    b2_row = env.room.purge(sib_b2)['data']
    assert b2_row['state'] == 'purged'
    assert b2_row['why'] == f'native_already_purged_by:{sib_a};already_absent:1'

    # Negative: deleting row whose members still contain a native .db path MUST still demand history_captures!
    with env.store.write('purge') as tx:
        tx.execute(
            "UPDATE purges SET state='deleting', members_json=?, started_at='2026-10-02T00:00:00Z', "
            "started_by='job:oc-history-sweep' WHERE target=?",
            (trim._canonical_json([str(files_c0['db'])]), sib_b3),
        )
    res_b3 = trim.purge_one(sib_b3, **env.sweep_kwargs())
    assert res_b3['ok'] is False and res_b3['reason'] == 'history_capture_not_recorded'
    assert env.room.purge(sib_b3)['data']['state'] == 'deleting'


def test_wo11_precutover_neon_original_restores_when_purges_row_exists(env, tmp_path):
    """WO-11 (F12): a Neon purges(state='purged') row with an existing pre-cutover antigravity-agy-*.tar.gz
    original restores files-only cleanly (leaving purges.state='purged'), while post-C7 purged rows without
    .tar.gz refuse antigravity_not_archived and active deleting rows refuse purge_not_purged:deleting."""

    def _seed_precutover_neon_tar(host_uuid: str, native_cid: str) -> tuple[str, str, Path]:
        ident = 'agy-' + host_uuid
        key = 'antigravity:' + ident
        meta = {'execution_id': ident, 'host_uuid': host_uuid, 'native_session_id': native_cid}
        files = {
            'agy-meta.json': json.dumps(meta).encode('utf-8'),
            f'run/{host_uuid}/g000001/prompt.md': b'precutover-prompt',
            f'native/brain/{native_cid}/note.txt': b'precutover-brain-bytes',
            f'native/conversations/{native_cid}.db': b'precutover-db-bytes',
        }
        manifest = {
            'format': 'session-history-original',
            'format_version': 2,
            'backend': 'antigravity',
            'id': ident,
            'key': key,
            'witnesses': {key: {'kind': 'antigravity-v2', 'files': []}},
            'files': [
                {'name': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                for name, data in files.items()
            ],
        }
        archive_path = history.original_path(env.settings, {'key': key, 'created_at': CREATED_MS})
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive_path, 'w:gz') as tar:
            for name, data in [('manifest.json', json.dumps(manifest).encode('utf-8')), *files.items()]:
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                tar.addfile(ti, io.BytesIO(data))
        env.con.execute(
            'INSERT INTO sessions ('
            'key, unit_key, backend, id, native_uuid, program_core, parent_key, kind, title, '
            'created_at, last_at, models_json, levels_json, turns, turn_facts_json, '
            'source_json, raw_bytes, witness, body_sha256, body_bytes, archived_at, '
            'pruned_at, restored_at, archive_version, is_subagent, agent_id, role, socket, cwd'
            ') VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                key, 'session:' + key, 'antigravity', ident, native_cid, None, None, 'quick', key,
                CREATED_MS, CREATED_MS, '[]', '[]', 0, '{}', '{}', 0, '{}', 'sha', 0, CREATED_MS,
                CREATED_MS, None, history.ARCHIVE_VERSION, 0, None, None, None, None,
            ),
        )
        env.con.commit()
        return key, ident, archive_path

    # A. Pre-cutover Neon session with BOTH purges(state='purged') AND verified .tar.gz -> files-only restore succeeds!
    h1, c1 = _uuid(985), _uuid(986)
    key1, sid1, _ = _seed_precutover_neon_tar(h1, c1)
    env.insert_session(sid1, engine='antigravity', engine_session_id=c1, run_dir=None, run_scope='/engine-room.slice/agy-985.scope')
    env.close_via_x6(sid1)
    with env.store.write('purge') as tx:
        tx.execute(
            "UPDATE purges SET state='purged', members_json='[]', ended_at='2026-10-02T00:00:00Z' WHERE target=?",
            (sid1,),
        )
    restore_root = tmp_path / 'wo11-restore-agy'
    restore_host_state = tmp_path / 'wo11-restore-host'
    res_ok = trim.restore_purged(
        key1,
        con=env.con,
        settings=env.settings,
        sources=history.Sources(projects=env.claude_projects, room=env.room),
        host=_FakeHost(restore_host_state),
        room=env.room,
        store=env.store,
        antigravity_root=restore_root,
        env={'OPENCODE_SESSION_ID': env.caller_id},
        require_caller=True,
    )
    item1 = res_ok['conversations'][0]
    assert item1['outcome'] == 'restored', item1
    assert item1['resumability'] == 'readable, not resumable'
    assert (restore_host_state / 'antigravity' / h1 / 'g000001' / 'prompt.md').read_bytes() == b'precutover-prompt'
    assert (restore_root / 'brain' / c1 / 'note.txt').read_bytes() == b'precutover-brain-bytes'
    assert (restore_root / 'conversations' / f'{c1}.db').read_bytes() == b'precutover-db-bytes'
    # Antigravity forbids 'restored': purges.state stays 'purged' and purges_restored stays empty.
    assert res_ok['purges_restored'] == []
    assert env.room.purge(sid1)['data']['state'] == 'purged'

    # B. Post-C7 Neon session with purges(state='purged') and NO .tar.gz -> refuses antigravity_not_archived.
    h2, c2 = _uuid(987), _uuid(988)
    sid2 = 'agy-' + h2
    env.insert_session(sid2, engine='antigravity', engine_session_id=c2, run_dir=None, run_scope='/engine-room.slice/agy-987.scope')
    env.close_via_x6(sid2)
    with env.store.write('purge') as tx:
        tx.execute(
            "UPDATE purges SET state='purged', members_json='[]', ended_at='2026-10-02T00:00:00Z' WHERE target=?",
            (sid2,),
        )
    res_post = trim.restore_purged(
        sid2,
        con=env.con,
        settings=env.settings,
        sources=history.Sources(projects=env.claude_projects, room=env.room),
        host=_FakeHost(restore_host_state),
        room=env.room,
        store=env.store,
        antigravity_root=restore_root,
        env={'OPENCODE_SESSION_ID': env.caller_id},
        require_caller=True,
    )
    assert res_post['conversations'][0]['outcome'] == 'refused'
    assert res_post['conversations'][0]['code'] == 'antigravity_not_archived'

    # C. Active 'deleting' Neon row (even WITH a pre-cutover .tar.gz) -> refuses purge_not_purged:deleting, zero writes!
    h3, c3 = _uuid(989), _uuid(990)
    key3, sid3, _ = _seed_precutover_neon_tar(h3, c3)
    env.insert_session(sid3, engine='antigravity', engine_session_id=c3, run_dir=None, run_scope='/engine-room.slice/agy-989.scope')
    env.close_via_x6(sid3)
    with env.store.write('purge') as tx:
        tx.execute(
            "UPDATE purges SET state='deleting', members_json='[]', started_at='2026-10-02T00:00:00Z', "
            "started_by='job:oc-history-sweep' WHERE target=?",
            (sid3,),
        )
    res_del = trim.restore_purged(
        key3,
        con=env.con,
        settings=env.settings,
        sources=history.Sources(projects=env.claude_projects, room=env.room),
        host=_FakeHost(restore_host_state),
        room=env.room,
        store=env.store,
        antigravity_root=restore_root,
        env={'OPENCODE_SESSION_ID': env.caller_id},
        require_caller=True,
    )
    assert res_del['conversations'][0]['outcome'] == 'refused'
    assert res_del['conversations'][0]['code'] == 'purge_not_purged:deleting'
    assert not (restore_root / 'brain' / c3).exists()
    assert not (restore_host_state / 'antigravity' / h3).exists()


def test_wo12_clockless_originals_land_in_unknown_and_claude_cwd_none_not_slash(env, tmp_path, monkeypatch):
    """WO-12 (F14): clockless Claude and OpenCode originals land in full-originals/unknown/ with zero
    now_ms() synthesis; unrecorded Claude cwd stores None (never '/') in host-record.json with clean hint."""
    # A. Clockless Claude purge (no History row -> created_at=None, no cwd in Room.trim_facts).
    c_uuid = _uuid(991)
    c_sid = 'cc-' + c_uuid
    c_tpath = _write_jsonl(env.claude_projects / 'wo12' / f'{c_uuid}.jsonl', _claude_records('wo12 claude'))
    env.insert_session(c_sid, engine='claude', transcript_path=str(c_tpath), run_dir=None)
    env.close_via_x6(c_sid)

    res_c = trim.purge_one(c_sid, **env.sweep_kwargs())
    assert res_c['ok'] is True and res_c['outcome'] == 'purged'
    c_apath = Path(res_c['archive_path'])
    assert c_apath.parent.name == 'unknown', c_apath
    assert c_apath.name == f'claude-{c_sid}.tar.gz'

    parsed_c = history.read_original(c_apath)
    assert parsed_c['record']['cwd'] is None

    # Restore Claude original with cwd=None -> clean hint without 'from None', 'from /', or 'cd /'.
    rest_c = trim.restore_purged(
        c_sid,
        con=env.con,
        settings=env.settings,
        sources=history.Sources(projects=env.claude_projects, room=env.room),
        room=env.room,
        store=env.store,
        env={'OPENCODE_SESSION_ID': env.caller_id},
        require_caller=True,
    )
    c_item = rest_c['conversations'][0]
    assert c_item['outcome'] == 'restored', c_item
    assert c_item['cwd'] is None
    assert f'claude --resume {c_uuid}' in c_item['detail']
    assert 'from None' not in c_item['detail']
    assert 'from /' not in c_item['detail']
    assert 'cd /' not in c_item['detail']

    # B. Clockless OpenCode purge (no History row AND native info.time omits 'created' -> unknown/).
    srv = _LocalOpenCodeServer(tmp_path / 'opencode-wo12')
    srv.start(monkeypatch)
    try:
        oc_id = 'ses_wo12_clockless'
        oc_info = {
            'id': oc_id,
            'parentID': None,
            'title': 'Clockless OpenCode',
            'location': {'directory': '/synthetic/opencode'},
            'time': {'updated': CREATED_MS + 1000},
        }
        oc_msgs = _oc_messages('w12')
        srv.put_session(oc_info, oc_msgs)
        env.insert_session(oc_id, engine='opencode')
        env.close_via_x6(oc_id)

        oc_sources = history.Sources(projects=env.claude_projects, opencode=oc_client, room=env.room)
        res_o = trim.purge_one(oc_id, **env.sweep_kwargs(sources=oc_sources, opencode=oc_client))
        assert res_o['ok'] is True and res_o['outcome'] == 'purged'
        o_apath = Path(res_o['archive_path'])
        assert o_apath.parent.name == 'unknown', o_apath
        assert o_apath.name == f'opencode-{oc_id}.tar.gz'
    finally:
        srv.stop()


def test_wo13_rowed_claude_explicit_paths_honored_and_unexpected_refused(env, tmp_path):
    """WO-13 (F19): rowed Claude purge validates every caller-named --path (transcript, sibling dir,
    and explicit run_dir when unrecorded), archives and deletes all of them under manifest verification,
    and refuses loudly on any unexpected/conflicting/symlink extra --path even when transcript_path is recorded."""
    env.set_cutover(BOOT_1)
    env.set_boot_id(BOOT_2)

    # A. Carried Claude row (transcript_path=None, run_dir=None) with BOTH --path <uuid>.jsonl and --path <run_dir>
    #    (plus sibling dir) -> all validated, archived into .tar.gz, and unlinked!
    c1_uuid = _uuid(992)
    c1_sid = 'cc-' + c1_uuid
    c1_tpath = _write_jsonl(env.claude_projects / 'wo13' / f'{c1_uuid}.jsonl', _claude_records('wo13 carried'))
    c1_sib = env.claude_projects / 'wo13' / c1_uuid
    (c1_sib / 'tool-results').mkdir(parents=True, exist_ok=True)
    (c1_sib / 'tool-results' / 'out.txt').write_text('sibling-payload', encoding='utf-8')
    c1_rd = env.host_state / c1_uuid
    (c1_rd / 'g000001').mkdir(parents=True, exist_ok=True)
    (c1_rd / 'g000001' / 'prompt.md').write_text('carried-run-prompt', encoding='utf-8')

    env.insert_session(
        c1_sid, engine='claude', transcript_path=None, run_dir=None, boot_id=None, drained_generation=None,
    )
    env.close_via_x6(c1_sid)

    # Unexpected extra path on carried row MUST fail loudly and leave everything untouched!
    extra_file = tmp_path / 'unexpected.jsonl'
    extra_file.write_text('{"x":1}\n', encoding='utf-8')
    bad_carried = trim.purge_one(
        c1_sid, **env.sweep_kwargs(), paths=[str(c1_tpath), str(c1_rd), str(extra_file)],
    )
    assert bad_carried['ok'] is False and 'claude_explicit_path_unrecognized:' in bad_carried['reason']
    assert c1_tpath.exists() and c1_rd.exists() and extra_file.exists()

    # Unexpected extra directory with wrong basename MUST fail loudly too!
    extra_dir = tmp_path / 'unrelated-dir'
    extra_dir.mkdir()
    bad_dir = trim.purge_one(
        c1_sid, **env.sweep_kwargs(), paths=[str(c1_tpath), str(extra_dir)],
    )
    assert bad_dir['ok'] is False and 'claude_explicit_path_unrecognized:' in bad_dir['reason']
    assert c1_tpath.exists() and extra_dir.exists()

    # Symlink extra path MUST fail loudly!
    sym_path = tmp_path / 'sym-link'
    sym_path.symlink_to(c1_rd)
    bad_sym = trim.purge_one(
        c1_sid, **env.sweep_kwargs(), paths=[str(c1_tpath), str(sym_path)],
    )
    assert bad_sym['ok'] is False and 'claude_explicit_path_symlink:' in bad_sym['reason']
    assert c1_tpath.exists() and c1_rd.exists()

    # Valid --path <uuid>.jsonl, --path <sibling>, --path <run_dir> -> all archived & unlinked!
    ok_carried = trim.purge_one(
        c1_sid, **env.sweep_kwargs(), paths=[str(c1_tpath), str(c1_sib), str(c1_rd)],
    )
    assert ok_carried['ok'] is True and ok_carried['outcome'] == 'purged'
    assert not c1_tpath.exists() and not c1_sib.exists() and not c1_rd.exists()
    parsed1 = history.read_original(Path(ok_carried['archive_path']))
    assert f'run/{c1_uuid}/g000001/prompt.md' in parsed1['members']
    assert f'projects/wo13/{c1_uuid}.jsonl' in parsed1['members']
    assert f'projects/wo13/{c1_uuid}/tool-results/out.txt' in parsed1['members']

    # B. Rowed Claude session whose transcript_path & run_dir ARE ALREADY recorded:
    #    passing an unexpected/conflicting --path MUST refuse loudly, never silently ignore it!
    c2_uuid = _uuid(993)
    c2_sid = 'cc-' + c2_uuid
    c2_tpath = _write_jsonl(env.claude_projects / 'wo13' / f'{c2_uuid}.jsonl', _claude_records('wo13 recorded'))
    c2_rd = env.host_state / c2_uuid
    (c2_rd / 'g000001').mkdir(parents=True, exist_ok=True)
    (c2_rd / 'g000001' / 'prompt.md').write_text('recorded-prompt', encoding='utf-8')
    env.insert_session(
        c2_sid, engine='claude', transcript_path=str(c2_tpath), run_dir=str(c2_rd), boot_id=BOOT_2,
    )
    env.close_via_x6(c2_sid)

    bad_recorded = trim.purge_one(c2_sid, **env.sweep_kwargs(), paths=[str(extra_file)])
    assert bad_recorded['ok'] is False and 'claude_explicit_path_unrecognized:' in bad_recorded['reason']
    assert c2_tpath.exists() and c2_rd.exists()
    assert env.room.purge(c2_sid)['data']['state'] == 'pending'

    other_rd = tmp_path / 'alt-state' / c2_uuid
    other_rd.mkdir(parents=True)
    bad_conflict_rd = trim.purge_one(c2_sid, **env.sweep_kwargs(), paths=[str(other_rd)])
    assert bad_conflict_rd['ok'] is False and 'claude_explicit_path_conflicts_recorded_run_dir:' in bad_conflict_rd['reason']
    assert c2_tpath.exists() and c2_rd.exists() and other_rd.exists()


def test_neon_post_c7_missing_transcript_path_diagnostic_reaches_summary_meta_and_cli(env, monkeypatch, capsys):
    """Item 1A (B6(a)): post-C7 Neon rows with missing or blank transcript_path are reported in
    _archive_body, projected into capture_summary (count + <=10 ids bounded by _summary_text(48)),
    stored in meta['last_capture'], spread into sweep_summary, and printed by CLI capture;
    pre-C7 carried rows (boot_id=None) are excluded and explicit-target capture still fails."""
    post_c7_null_sids = []
    for i in range(10):
        sid = 'agy-' + _uuid(9100 + i)
        env.insert_session(
            sid, engine='antigravity', engine_session_id=_uuid(9200 + i),
            transcript_path=None, boot_id=BOOT_1, close_requested_at=None, drained_generation=None,
        )
        post_c7_null_sids.append(sid)
    for i in range(2):
        sid = 'agy-' + _uuid(9110 + i)
        env.insert_session(
            sid, engine='antigravity', engine_session_id=_uuid(9210 + i),
            transcript_path='   \t ', boot_id=BOOT_1, close_requested_at=None, drained_generation=None,
        )
        post_c7_null_sids.append(sid)

    # Pre-C7 carried Neon row (boot_id=None, transcript_path=None) must NOT be counted as post-C7 missing.
    pre_c7_sid = 'agy-' + _uuid(9190)
    env.insert_session(
        pre_c7_sid, engine='antigravity', engine_session_id=_uuid(9290),
        transcript_path=None, boot_id=None, close_requested_at=None, drained_generation=None,
    )

    # Valid post-C7 Neon row with transcript_path captures normally and is NOT reported missing.
    good_cid = _uuid(9295)
    good_sid = 'agy-' + _uuid(9195)
    good_files = env.create_neon_native(good_cid)
    env.insert_session(
        good_sid, engine='antigravity', engine_session_id=good_cid,
        transcript_path=str(good_files['transcript']), boot_id=BOOT_1, close_requested_at=None, drained_generation=None,
    )

    iso_sources = history.Sources(projects=env.claude_projects, opencode=_EmptyOpenCode(), room=env.room)
    report = history.capture(
        env.con,
        env.settings,
        sources=iso_sources,
        room=env.room,
        engine_store=env.store,
        recorded_by='job:oc-history-capture',
    )
    assert report['state'] == 'ok'
    assert report['failed'] == 0
    assert report['archived'] == 1
    assert 'neon_without_transcript_path' in report
    assert sorted(report['neon_without_transcript_path']) == sorted(post_c7_null_sids)
    assert pre_c7_sid not in report['neon_without_transcript_path']
    assert good_sid not in report['neon_without_transcript_path']

    # capture_summary projects integer count and at most 10 bounded IDs (fails if allowlist drops them).
    summary = history.capture_summary(report)
    assert summary['neon_without_transcript_path'] == 12
    assert isinstance(summary['neon_without_transcript_path'], int)
    assert len(summary['neon_without_transcript_path_ids']) == 10
    assert summary['neon_without_transcript_path_ids'] == report['neon_without_transcript_path'][:10]

    # _summary_text(value, 48) bounds overlong IDs cleanly.
    overlong = history.capture_summary({'neon_without_transcript_path': ['agy-' + ('x' * 80)]})
    assert overlong['neon_without_transcript_path'] == 1
    assert len(overlong['neon_without_transcript_path_ids'][0]) == 48

    # meta['last_capture'] in archive.sqlite3 stores the projected summary fields.
    raw_meta = history.meta_get(env.con, 'last_capture')
    assert raw_meta is not None
    stored_meta = json.loads(raw_meta)
    assert stored_meta['neon_without_transcript_path'] == 12
    assert len(stored_meta['neon_without_transcript_path_ids']) == 10

    # sweep_summary spreads capture_summary so both fields reach sweep consumers.
    sw_summary = history.sweep_summary({**report, 'exports': {'exported': [], 'failures': []}})
    assert sw_summary['neon_without_transcript_path'] == 12
    assert len(sw_summary['neon_without_transcript_path_ids']) == 10

    # Explicit target capture on a missing-path Neon row STILL fails loudly with capture_source_missing.
    explicit = history.archive(
        env.con,
        history.Selection(sessions={'antigravity:' + post_c7_null_sids[0]}),
        sources=iso_sources,
        room=env.room,
        settings=env.settings,
        engine_store=env.store,
        recorded_by='job:oc-history-capture',
    )
    assert explicit['failed'] == 1
    assert explicit['failures'][0]['code'] == 'capture_source_missing'

    # CLI capture projection (`oc_history.main(['capture'])`) prints both summary fields on stdout.
    env.set_attested_unit('oc-history-capture.service')
    monkeypatch.setattr(oc_history_settings, 'load', lambda path=None: env.settings)
    real_sources_cls = history.Sources
    monkeypatch.setattr(
        history,
        'Sources',
        lambda *a, **kw: real_sources_cls(projects=env.claude_projects, opencode=_EmptyOpenCode(), room=env.room),
    )
    capsys.readouterr()
    rc = history.main(['capture'])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out['neon_without_transcript_path'] == 12
    assert len(cli_out['neon_without_transcript_path_ids']) == 10
    assert cli_out['neon_without_transcript_path_ids'] == sorted(post_c7_null_sids)[:10]


def test_sweep_purges_bounded_held_notice_preserves_stored_why_public_held_and_committed_engine(env, monkeypatch):
    """Item 1C (R4) F2 integration: sweep_purges sends no Mail notice when P is empty; when P is
    non-empty, lists all planned entries completely, bounds inline (<=25) and grouped (>25) held
    sections under 4 KiB using committed purges.engine (fresh_active AND tx recheck, never ID prefix),
    always appends the --list footer, and preserves unclipped stored purges.why and public result['held']."""
    env.set_cutover(BOOT_1)
    env.set_boot_id(BOOT_1)

    long_multiline_why = (
        'opencode_delete_http_502:ses_held_long:<html>\n<title>Bad Gateway</title>\r\n'
        + ('E' * 10240)
    )

    # Seed one held opencode purge with a misleading 'cc-' prefix target to prove engine comes from
    # committed purges.engine, never from ID prefix, and carrying a 10 KiB multiline stored purges.why.
    misleading_target = 'cc-lookalike-opencode-row'
    with env.store.write('purge') as tx:
        tx.execute(
            "INSERT INTO purges (target, engine, state, plan_count, why) "
            "VALUES (?, 'opencode', 'plan_returned', 1, ?)",
            (misleading_target, long_multiline_why),
        )

    # Phase A: P is empty -> NO purge-plan: Mail notice sent, result['held'] preserves exact unclipped tuple.
    sw_empty = trim.sweep_purges(**env.sweep_kwargs())
    assert sw_empty['planned'] == []
    assert sw_empty['notice_key'] is None
    assert sw_empty['held'] == [(misleading_target, long_multiline_why)]
    assert env.store.read("SELECT COUNT(*) AS n FROM messages WHERE key LIKE 'purge-plan:%'")[0]['n'] == 0
    assert env.room.purge(misleading_target)['data']['why'] == long_multiline_why

    # Phase B: Non-empty P + <= 25 held rows (including a row held inside the Step-3 tx recheck loop).
    plan_cid = _uuid(9501)
    plan_sid = 'cc-' + plan_cid
    plan_tpath = _write_jsonl(env.claude_projects / 'item1c' / f'{plan_cid}.jsonl', _claude_records('1c plan'))
    env.insert_session(plan_sid, engine='claude', transcript_path=str(plan_tpath), run_dir=None, boot_id=BOOT_1)
    env.close_via_x6(plan_sid)

    recheck_cid = _uuid(9502)
    recheck_sid = 'agy-' + recheck_cid
    recheck_files = env.create_neon_native(recheck_cid)
    recheck_scope = '/engine-room.slice/agy-9502-g1.scope'
    env.set_scope_populated(recheck_scope, 0)
    env.insert_session(
        recheck_sid, engine='antigravity', engine_session_id=recheck_cid,
        transcript_path=str(recheck_files['transcript']), run_dir=None, run_scope=recheck_scope, boot_id=BOOT_1,
    )
    env.close_via_x6(recheck_sid)

    real_eval = trim._eval_planning_predicate

    def _hold_on_tx_recheck(reading, target, *, tx=None, **kwargs):
        if target == recheck_sid and tx is not None:
            return ('tx_recheck_race:concurrent_hold', None)
        return real_eval(reading, target, tx=tx, **kwargs)

    monkeypatch.setattr(trim, '_eval_planning_predicate', _hold_on_tx_recheck)
    sw_inline = trim.sweep_purges(**env.sweep_kwargs())
    monkeypatch.setattr(trim, '_eval_planning_predicate', real_eval)

    assert [p['target'] for p in sw_inline['planned']] == [plan_sid]
    assert sw_inline['notice_key'] is not None
    # Public result['held'] keeps exact (target, unclipped_reason) 2-tuples!
    assert sw_inline['held'] == sorted([
        (misleading_target, long_multiline_why),
        (recheck_sid, 'tx_recheck_race:concurrent_hold'),
    ])
    assert env.room.purge(misleading_target)['data']['why'] == long_multiline_why

    inline_msg = env.room.message_by_key(sw_inline['notice_key'])['data']
    inline_body = inline_msg['body']
    assert f'- {plan_sid} | program=freestanding | engine=claude | plan_count=1' in inline_body
    inline_held_sec = inline_body[inline_body.index('\nHeld active purges (2):\n'):]
    assert len(inline_held_sec.encode('utf-8')) < 4096
    assert f'- {misleading_target} (opencode): opencode_delete_http_502:' in inline_held_sec
    assert f'- {recheck_sid} (antigravity): tx_recheck_race:concurrent_hold' in inline_held_sec
    assert inline_held_sec.endswith('Full held list: oc.sh history purge --list')
    for line in inline_held_sec.split('\n'):
        assert '\r' not in line

    # Phase C: Non-empty P + > 25 held rows across all engines -> grouped bounded notice (< 4 KiB) + complete P.
    plan2_cid = _uuid(9510)
    plan2_sid = 'cc-' + plan2_cid
    plan2_tpath = _write_jsonl(env.claude_projects / 'item1c' / f'{plan2_cid}.jsonl', _claude_records('1c plan 2'))
    env.insert_session(plan2_sid, engine='claude', transcript_path=str(plan2_tpath), run_dir=None, boot_id=BOOT_1)
    env.close_via_x6(plan2_sid)

    with env.store.write('purge') as tx:
        for i in range(28):
            tx.execute(
                "INSERT INTO purges (target, engine, state, plan_count, why) "
                "VALUES (?, 'antigravity', 'plan_returned', 1, ?)",
                (f'agy-held-group-{i:02d}', f'sibling_held:agy-held-group-{i:02d}:not_closed'),
            )

    sw_grouped = trim.sweep_purges(**env.sweep_kwargs())
    # Both plan2_sid and recheck_sid are now plannable (real_eval restored); all planned targets listed!
    planned_targets = [p['target'] for p in sw_grouped['planned']]
    assert plan2_sid in planned_targets and recheck_sid in planned_targets
    assert sw_grouped['notice_key'] is not None
    # Public result['held'] stays exact unclipped (target, reason) 2-tuples (plan_sid is planned+waiting, plus 29 plan_returned = 30 held).
    assert all(isinstance(item, tuple) and len(item) == 2 for item in sw_grouped['held'])
    held_dict = dict(sw_grouped['held'])
    assert held_dict[misleading_target] == long_multiline_why
    assert env.room.purge(misleading_target)['data']['why'] == long_multiline_why

    grp_body = env.room.message_by_key(sw_grouped['notice_key'])['data']['body']
    for t in planned_targets:
        assert f'- {t} |' in grp_body
    grp_held_sec = grp_body[grp_body.index(f'\nHeld active purges ({len(sw_grouped["held"])}):\n'):]
    assert len(grp_held_sec.encode('utf-8')) < 4096
    assert '- antigravity | sibling_held: 28' in grp_held_sec
    assert '- opencode | opencode_delete_http_502: 1' in grp_held_sec
    assert grp_held_sec.endswith('Full held list: oc.sh history purge --list')


# ------------------------------------------------------------------ 13. UnitSpec [ap:82ZNOZ] P2 legacy Neon + error detail


def _seed_legacy_stamped_v3_neon(con, *, sid: str, cid: str, pruned_at: int = 1797041106969) -> str:
    import zlib

    key = 'antigravity:' + sid
    legacy_turns = [{'seq': 0, 'role': 'user', 'ts': CREATED_MS, 'text': 'Legacy v3 body', 'id': 'legacy-1'}]
    raw = history.compact(legacy_turns).encode('utf-8')
    compressed = zlib.compress(raw, 6)
    legacy_witness = history.compact(
        {'kind': 'antigravity-native', 'files': [{'path': f'/legacy/{cid}/steps.jsonl', 'offset': 42, 'prefix_sha256': '0' * 64}]},
        sort_keys=True,
    )
    row_dict = {
        'key': key,
        'backend': 'antigravity',
        'id': sid,
        'parent_key': None,
        'kind': 'session',
        'unit_key': 'session:' + key,
        'program_core': None,
        'manager_session': None,
        'role': 'worker',
        'socket': None,
        'cwd': None,
        'title': sid,
        'chosen_name': None,
        'created_at': CREATED_MS,
        'first_at': CREATED_MS,
        'last_at': CREATED_MS,
        'archived_at': CREATED_MS,
        'pruned_at': pruned_at,
        'restored_at': None,
        'outcome': None,
        'turns': len(legacy_turns),
        'cost_usd': None,
        'tokens_json': None,
        'models_json': '[]',
        'levels_json': '[]',
        'raw_bytes': len(raw),
        'body_bytes': len(compressed),
        'body_sha256': hashlib.sha256(raw).hexdigest(),
        'witness': legacy_witness,
        'archive_version': 3,
        'source_json': history.compact({'kind': 'antigravity_native'}),
        'telemetry_json': None,
        'turn_facts_json': '{}',
        'notes_json': '{}',
        'is_subagent': 0,
        'agent_id': None,
    }
    row_dict = history._prepare_session_row(row_dict)
    con.execute('BEGIN IMMEDIATE')
    try:
        history._upsert(con, 'sessions', history.SESSION_COLUMNS, row_dict)
        history._upsert(con, 'bodies', ('key', 'codec', 'body'), {'key': key, 'codec': 'zlib-json', 'body': compressed})
        history.refresh_unit(con, row_dict['unit_key'], at=CREATED_MS)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return key


def test_purge_one_captures_and_purges_legacy_stamped_neon_row_end_to_end(env):
    """P2 acceptance test (§5.3): purge_one captures a legacy v3 pruned_at-stamped Neon row to v5,
    verifies stored_turns, deletes native members, commits purged, and exports cleanly."""
    env.set_cutover(BOOT_1)
    env.set_boot_id(BOOT_2)
    c0 = _uuid(9601)
    sid = 'agy-' + _uuid(9611)
    files = env.create_neon_native(c0, records=_neon_records('Legacy Neon prompt', 'Legacy Neon answer'))
    rd = env.host_state / 'runs' / sid
    rd.mkdir(parents=True)
    (rd / 'meta.json').write_text('{"id": "' + sid + '"}\n', encoding='utf-8')

    env.insert_session(
        sid,
        engine='antigravity',
        engine_session_id=c0,
        transcript_path=None,
        run_dir=str(rd),
        run_scope=None,
        boot_id=None,
        drained_generation=None,
    )
    env.close_via_x6(sid)
    legacy_pruned_at = 1797041106969
    key = _seed_legacy_stamped_v3_neon(env.con, sid=sid, cid=c0, pruned_at=legacy_pruned_at)

    res = trim.purge_one(
        sid,
        transcript_path=str(files['transcript']),
        require_caller=True,
        **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}),
    )
    assert res['ok'] is True, res
    assert res['outcome'] == 'purged'
    assert res['members']
    for member in res['members']:
        assert not os.path.lexists(member)
    assert not files['db'].exists() and not files['brain'].exists() and not files['ann'].exists() and not rd.exists()

    prow = env.room.purge(sid)
    assert prow['ok'] is True and prow['data']['state'] == 'purged'
    hc = env.room.history_capture(sid)
    assert hc['ok'] is True and hc['data']['status'] == 'captured'

    arow = dict(env.con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
    assert arow['archive_version'] == 5
    assert arow['pruned_at'] is None
    assert arow['archived_at'] > legacy_pruned_at
    assert json.loads(arow['witness'])['kind'] == 'antigravity-transcript'
    stored_row, turns = history.stored_turns(env.con, key)
    assert stored_row['body_sha256'] == hc['data']['body_sha256']
    assert len(turns) == 2

    exp = history.export_archive(env.con, env.settings)
    assert exp['failures'] == [] and len(exp['exported']) == 1


def test_neon_capture_error_detail_preserved_across_all_history_trim_paths_and_grouped_notices(env):
    """P2 acceptance test (§5.3): all 7 NeonCaptureError catch sites in history_trim preserve
    <error.code>:<non-empty detail> and _format_plan_notice_body groups >25 held rows cleanly by code prefix."""
    env.set_cutover(BOOT_1)
    env.set_boot_id(BOOT_2)
    caller_kw = lambda: env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id})

    # Site 1 (:2076): Case 1 recorded transcript_path missing -> _read_and_hash_neon_source
    c1a = _uuid(9701)
    s1a = 'agy-' + _uuid(9711)
    f1a = env.create_neon_native(c1a)
    f1a['transcript'].unlink()
    env.insert_session(s1a, engine='antigravity', engine_session_id=c1a, transcript_path=str(f1a['transcript']), boot_id=BOOT_1)
    env.close_via_x6(s1a)
    r1a = trim.purge_one(s1a, require_caller=True, **caller_kw())
    assert r1a['ok'] is False and r1a['outcome'] == 'held'
    assert r1a['reason'].startswith('capture_source_missing:') and len(r1a['reason']) > len('capture_source_missing:')

    # Site 2 (:2109): Case 1 recorded transcript_path corrupt JSONL via purge_one AND sweep_purges Step 2 withdrawal
    c1b = _uuid(9702)
    s1b = 'agy-' + _uuid(9712)
    f1b = env.create_neon_native(c1b)
    f1b['transcript'].write_bytes(b'{"broken json\n')
    env.insert_session(s1b, engine='antigravity', engine_session_id=c1b, transcript_path=str(f1b['transcript']), boot_id=BOOT_1)
    env.close_via_x6(s1b)
    r1b = trim.purge_one(s1b, require_caller=True, **caller_kw())
    assert r1b['ok'] is False and r1b['outcome'] == 'held'
    assert r1b['reason'].startswith('capture_decode_failed:') and len(r1b['reason']) > len('capture_decode_failed:')

    # Site 3 (:2128): Case 2 explicit --transcript-path older_capture refusal via purge_one & purge_batch
    c2 = _uuid(9703)
    s2 = 'agy-' + _uuid(9713)
    turn1 = _neon_records('Prefix turn 1', 'Prefix reply 1')[0]
    two_turns = _neon_records('Prefix turn 1', 'Prefix reply 1')
    f2 = env.create_neon_native(c2, records=two_turns)
    env.insert_session(s2, engine='antigravity', engine_session_id=c2, transcript_path=None, boot_id=None, drained_generation=None)
    env.close_via_x6(s2)
    # Seed archive with the full 2-turn v5 transcript, then pass a 1-turn prefix as explicit --transcript-path.
    full_red = history.reduce_antigravity(f2['transcript'], engine_session_id=c2, host_session_id=s2)
    full_row = history._archive_row(
        'antigravity:' + s2, 'antigravity', s2, None, full_red,
        source_json=history.compact({'kind': 'antigravity_transcript'}),
    )
    assert history.write_session(env.con, full_row, full_red, settings=env.settings) is True
    prefix_path = _write_jsonl(env.root / 'explicit-prefix/transcript_full.jsonl', [turn1])
    r2_one = trim.purge_one(s2, transcript_path=str(prefix_path), require_caller=True, **caller_kw())
    assert r2_one['ok'] is False and r2_one['outcome'] == 'held'
    assert r2_one['reason'].startswith('archive_write_refused:')
    assert 'older_capture' in r2_one['reason']
    assert 'body_sha256 mismatch' not in r2_one['reason']

    r2_batch = trim.purge_batch([s2], transcript_path=str(prefix_path), require_caller=True, **caller_kw())
    assert len(r2_batch['held']) == 1 and r2_batch['held'][0]['target'] == s2
    assert r2_batch['held'][0]['reason'].startswith('archive_write_refused:')
    assert 'older_capture' in r2_batch['held'][0]['reason']
    assert 'body_sha256 mismatch' not in r2_batch['held'][0]['reason']

    # Site 4 (:2184): Case 3 carried files[0] witness -> _read_and_hash_neon_source fails (incomplete trailing line)
    c3a = _uuid(9704)
    s3a = 'agy-' + _uuid(9714)
    f3a = env.create_neon_native(c3a)
    f3a['transcript'].write_bytes(b'{"step_index":1}')  # no trailing newline -> _read_and_hash_neon_source raises capture_decode_failed
    env.insert_session(s3a, engine='antigravity', engine_session_id=c3a, transcript_path=None, boot_id=None, drained_generation=None)
    env.close_via_x6(s3a)
    key3a = _seed_legacy_stamped_v3_neon(env.con, sid=s3a, cid=c3a, pruned_at=None)
    env.con.execute(
        'UPDATE sessions SET witness=? WHERE key=?',
        (history.compact({'kind': 'antigravity-native', 'files': [{'path': str(f3a['transcript']), 'offset': 999, 'prefix_sha256': 'a' * 64}]}, sort_keys=True), key3a),
    )
    env.con.commit()
    r3a = trim.purge_one(s3a, require_caller=True, **caller_kw())
    assert r3a['ok'] is False and r3a['outcome'] == 'held'
    assert r3a['reason'].startswith('capture_decode_failed:') and 'incomplete trailing JSONL line' in r3a['reason']

    # Site 5 (:2223): Case 3 carried files[0] witness -> capture_neon fails on corrupt JSONL with newline
    c3b = _uuid(9705)
    s3b = 'agy-' + _uuid(9715)
    f3b = env.create_neon_native(c3b)
    f3b['transcript'].write_bytes(b'{"corrupt carried\n')
    env.insert_session(s3b, engine='antigravity', engine_session_id=c3b, transcript_path=None, boot_id=None, drained_generation=None)
    env.close_via_x6(s3b)
    key3b = _seed_legacy_stamped_v3_neon(env.con, sid=s3b, cid=c3b, pruned_at=None)
    env.con.execute(
        'UPDATE sessions SET witness=? WHERE key=?',
        (history.compact({'kind': 'antigravity-native', 'files': [{'path': str(f3b['transcript']), 'offset': 999, 'prefix_sha256': 'b' * 64}]}, sort_keys=True), key3b),
    )
    env.con.commit()
    r3b = trim.purge_one(s3b, require_caller=True, **caller_kw())
    assert r3b['ok'] is False and r3b['outcome'] == 'held'
    assert r3b['reason'].startswith('capture_decode_failed:') and len(r3b['reason']) > len('capture_decode_failed:')

    # Site 6 (:2809): NULL engine_session_id explicit --transcript-path decode failure
    s_null = 'agy-' + _uuid(9716)
    bad_null_tpath = env.root / 'null-esid-corrupt.jsonl'
    bad_null_tpath.write_bytes(b'{"broken null esid\n')
    env.insert_session(s_null, engine='antigravity', engine_session_id=None, transcript_path=None, boot_id=None, drained_generation=None)
    env.close_via_x6(s_null)
    r_null = trim.purge_one(s_null, transcript_path=str(bad_null_tpath), require_caller=True, **caller_kw())
    assert r_null['ok'] is False and r_null['outcome'] == 'held'
    assert r_null['reason'].startswith('capture_decode_failed:') and len(r_null['reason']) > len('capture_decode_failed:')

    # Site 7 (:3179): foreign:antigravity:* explicit --transcript-path decode failure
    c_for = _uuid(9707)
    env.create_neon_native(c_for)
    bad_for_tpath = env.root / 'foreign-corrupt.jsonl'
    bad_for_tpath.write_bytes(b'{"broken foreign\n')
    r_for = trim.purge_one(f'foreign:antigravity:{c_for}', transcript_path=str(bad_for_tpath), require_caller=True, **caller_kw())
    assert r_for['ok'] is False and r_for['outcome'] == 'held'
    assert r_for['reason'].startswith('capture_decode_failed:') and len(r_for['reason']) > len('capture_decode_failed:')

    # Step 2 withdrawal via sweep_purges preserves code:detail in withdrawn[i]['why'] and Room.purge['why'].
    with env.store.write('purge') as tx:
        tx.execute("UPDATE purges SET state='pending', plan_count=0, why=NULL WHERE target=?", (s1b,))
    # Plan only s1b (other rows have no recorded path or missing path, wait: s1a has missing path which still passes planning predicate, so mark it star temporarily? No, sweep_purges plans both; passing notice runs Step 2 on both!)
    sw_plan = trim.sweep_purges(**env.sweep_kwargs())
    assert sw_plan['notice_key'] is not None
    env.mark_notice(sw_plan['notice_key'], 'passed')
    sw_exec = trim.sweep_purges(**env.sweep_kwargs())
    w_s1b = next(w for w in sw_exec['withdrawn'] if w['target'] == s1b)
    assert w_s1b['why'].startswith('capture_decode_failed:') and len(w_s1b['why']) > len('capture_decode_failed:')
    assert env.room.purge(s1b)['data']['why'] == w_s1b['why']
    w_s1a = next(w for w in sw_exec['withdrawn'] if w['target'] == s1a)
    assert w_s1a['why'].startswith('capture_source_missing:') and len(w_s1a['why']) > len('capture_source_missing:')
    assert env.room.purge(s1a)['data']['why'] == w_s1a['why']

    # _format_plan_notice_body groups >25 held rows cleanly by reason.partition(':')[0].
    held_many = [
        (f'agy-ref-{i:02d}', 'antigravity', f'archive_write_refused:antigravity:agy-ref-{i:02d}: older_capture: detail {i}')
        for i in range(27)
    ]
    notice_body = trim._format_plan_notice_body([(s1b, None, 'antigravity', 1)], held_many)
    assert '- antigravity | archive_write_refused: 27' in notice_body
    assert notice_body.endswith('Full held list: oc.sh history purge --list')


def test_forward_recorded_path_neon_and_unmodified_holds_unaffected(env):
    """P2 preservation test (§5.3): forward recorded-path Neon purges automatically; starred legacy row,
    live F_OFD_SETLK holder, and drain_not_observed continue holding with zero deletion."""
    # (a) Post-fix recorded-path v5 Neon row (pruned_at IS NULL) captures and purges via automatic sweep_purges.
    c_fwd = _uuid(9801)
    s_fwd = 'agy-' + _uuid(9811)
    f_fwd = env.create_neon_native(c_fwd, records=_neon_records('Forward prompt', 'Forward reply'))
    scope_fwd = '/engine-room.slice/agy-9811-g1.scope'
    env.set_scope_populated(scope_fwd, 0)
    env.insert_session(
        s_fwd, engine='antigravity', engine_session_id=c_fwd,
        transcript_path=str(f_fwd['transcript']), run_scope=scope_fwd, boot_id=BOOT_1,
    )
    env.close_via_x6(s_fwd)
    sw1 = trim.sweep_purges(**env.sweep_kwargs())
    assert [p['target'] for p in sw1['planned']] == [s_fwd]
    env.mark_notice(sw1['notice_key'], 'passed')
    sw2 = trim.sweep_purges(**env.sweep_kwargs())
    assert [p['target'] for p in sw2['purged']] == [s_fwd]
    assert not f_fwd['db'].exists()
    assert env.room.purge(s_fwd)['data']['state'] == 'purged'
    assert env.room.history_capture(s_fwd)['data']['status'] == 'captured'

    # (b) Starred legacy stamped Neon row still holds marked:star (zero capture bypass, zero deletion).
    env.set_cutover(BOOT_1)
    c_star = _uuid(9802)
    s_star = 'agy-' + _uuid(9812)
    f_star = env.create_neon_native(c_star)
    env.insert_session(s_star, engine='antigravity', engine_session_id=c_star, transcript_path=None, boot_id=None, drained_generation=None)
    env.close_via_x6(s_star)
    _seed_legacy_stamped_v3_neon(env.con, sid=s_star, cid=c_star, pruned_at=1797041106969)
    with env.store.write('mark') as tx:
        tx.execute("INSERT INTO mark_marks (subject, kind, value, set_at) VALUES (?, 'star', '1', 100.0)", ('session:' + s_star,))
    r_star = trim.purge_one(
        s_star, transcript_path=str(f_star['transcript']), require_caller=True,
        **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}),
    )
    assert r_star['ok'] is False and r_star['reason'] == 'marked:star'
    assert f_star['db'].exists()

    # (c) Live F_OFD_SETLK holder still holds sqlite_lock_held:... (zero deletion).
    c_lock = _uuid(9803)
    s_lock = 'agy-' + _uuid(9813)
    f_lock = env.create_neon_native(c_lock)
    scope_lock = '/engine-room.slice/agy-9813-g1.scope'
    env.set_scope_populated(scope_lock, 0)
    env.insert_session(s_lock, engine='antigravity', engine_session_id=c_lock, transcript_path=str(f_lock['transcript']), run_scope=scope_lock, boot_id=BOOT_1)
    env.close_via_x6(s_lock)
    holder_script = (
        'import os, sqlite3, sys\n'
        'con = sqlite3.connect(sys.argv[1], isolation_level=None)\n'
        'con.execute("BEGIN EXCLUSIVE")\n'
        'sys.stdout.write(f"{os.getpid()}\\n")\n'
        'sys.stdout.flush()\n'
        'sys.stdin.read()\n'
        'con.rollback()\n'
        'con.close()\n'
    )
    proc = subprocess.Popen(
        [sys.executable, '-c', holder_script, str(f_lock['db'])],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        holder_pid = int(proc.stdout.readline().strip())
        r_lock = trim.purge_one(s_lock, require_caller=True, **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}))
        assert r_lock['ok'] is False and r_lock['reason'] == f'sqlite_lock_held:{c_lock}.db:pid={holder_pid}'
        assert f_lock['db'].exists()
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)

    # (d) drain_not_observed on same boot still holds (zero deletion).
    c_drain = _uuid(9804)
    s_drain = 'agy-' + _uuid(9814)
    f_drain = env.create_neon_native(c_drain)
    scope_drain = '/engine-room.slice/agy-9814-g1.scope'
    env.set_scope_populated(scope_drain, 0)
    env.insert_session(
        s_drain, engine='antigravity', engine_session_id=c_drain,
        transcript_path=str(f_drain['transcript']), run_scope=scope_drain,
        boot_id=BOOT_1, generation=2, drained_generation=1,
    )
    env.close_via_x6(s_drain)
    r_drain = trim.purge_one(s_drain, require_caller=True, **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}))
    assert r_drain['ok'] is False and r_drain['reason'] == 'drain_not_observed'
    assert f_drain['db'].exists()


def _spawn_real_channel_generation(gen_dir: Path, *, stdout_text: str, stderr_text: str) -> tuple[int, int]:
    """Produce a real producer channel directory via channels.spawn with a credential-free local Python child."""
    from claude_headless import channels

    gen_dir.mkdir(parents=True, exist_ok=True)
    child_code = (
        'import sys\n'
        'sys.stdout.write(sys.argv[1])\n'
        'sys.stdout.flush()\n'
        'sys.stderr.write(sys.argv[2])\n'
        'sys.stderr.flush()\n'
    )
    proc = channels.spawn(
        [sys.executable, '-c', child_code, stdout_text, stderr_text],
        run_dir=gen_dir,
        cwd=str(gen_dir),
        env=dict(os.environ),
    )
    try:
        if proc.popen is not None:
            proc.popen.wait(timeout=10)
    finally:
        proc.close_readers()
    fifo_st = os.lstat(gen_dir / 'stdin.fifo')
    return fifo_st.st_dev, fifo_st.st_ino


def test_p1_claude_real_channels_spawn_fifo_layout_end_to_end_and_retired_empty_stdout(env):
    """P1 semantic red on old code: real channels.spawn stdin.fifo archives as typed metadata and purges cleanly."""
    native = _uuid(9901)
    sid = 'cc-' + native
    slug_dir = env.claude_projects / 'proj-p1-fifo'
    tpath = _write_jsonl(slug_dir / f'{native}.jsonl', _claude_records('P1 FIFO prompt', 'P1 FIFO reply'))
    run_dir = env.host_state / native
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / 'prompt.md').write_text('P1 root birth prompt', encoding='utf-8')
    (run_dir / 'settings.json').write_text('{"p1":true}', encoding='utf-8')
    (run_dir / 'mcp.json').write_text('{"mcpServers":{}}', encoding='utf-8')
    (run_dir / 'launch.json').write_text('{"argv":["claude"]}', encoding='utf-8')

    g1_dir = run_dir / 'g000001'
    g2_dir = run_dir / 'g000002'
    g1_dev, g1_ino = _spawn_real_channel_generation(g1_dir, stdout_text='superseded-wire-output\n', stderr_text='g1-err\n')
    g2_dev, g2_ino = _spawn_real_channel_generation(g2_dir, stdout_text='current-wire-output\n', stderr_text='g2-err\n')
    # Simulate legitimately retired superseded stdout (0-byte regular file under C3/C9).
    with open(g1_dir / 'stdout.bin', 'r+b') as handle:
        os.ftruncate(handle.fileno(), 0)
    assert (g1_dir / 'stdout.bin').stat().st_size == 0
    assert (g2_dir / 'stdout.bin').read_bytes() == b'current-wire-output\n'

    env.insert_session(
        sid,
        engine='claude',
        transcript_path=str(tpath),
        run_dir=str(run_dir),
        generation=2,
        drained_generation=2,
    )
    with env.store.write('state') as tx:
        tx.execute('UPDATE sessions SET spool = ? WHERE id = ?', (str(g2_dir / 'stdout.bin'), sid))
    env.close_via_x6(sid)

    sw_plan = trim.sweep_purges(**env.sweep_kwargs())
    assert [p['target'] for p in sw_plan['planned']] == [sid]
    env.mark_notice(sw_plan['notice_key'], 'passed')

    sw_apply = trim.sweep_purges(**env.sweep_kwargs())
    # On old production code, this fails specifically with claude_rundir_member_not_regular and purges nothing!
    assert [p['target'] for p in sw_apply['purged']] == [sid], f"unexpected sweep outcome: {sw_apply!r}"
    assert not run_dir.exists()
    assert not tpath.exists()

    prow = env.room.purge(sid)['data']
    assert prow['state'] == 'purged'
    assert prow['archive_path'] and Path(prow['archive_path']).is_file()
    members = json.loads(prow['members_json'])
    assert str(g1_dir / 'stdin.fifo') in members
    assert str(g2_dir / 'stdin.fifo') in members

    parsed = history.read_original(prow['archive_path'])
    assert parsed['manifest']['format_version'] == 1
    assert parsed['runtime_channels'] == [
        {
            'name': f'run/{native}/g000001/stdin.fifo',
            'path': str(g1_dir / 'stdin.fifo'),
            'kind': 'fifo',
            'dev': g1_dev,
            'ino': g1_ino,
        },
        {
            'name': f'run/{native}/g000002/stdin.fifo',
            'path': str(g2_dir / 'stdin.fifo'),
            'kind': 'fifo',
            'dev': g2_dev,
            'ino': g2_ino,
        },
    ]
    # FIFOs have zero tar payload; legitimately retired stdout archives as 0 bytes (never reconstructed).
    assert f'run/{native}/g000001/stdin.fifo' not in parsed['members']
    assert f'run/{native}/g000002/stdin.fifo' not in parsed['members']
    assert parsed['members'][f'run/{native}/g000001/stdout.bin'] == b''
    assert parsed['members'][f'run/{native}/g000002/stdout.bin'] == b'current-wire-output\n'
    assert parsed['members'][f'run/{native}/g000001/stderr.bin'] == b'g1-err\n'
    assert parsed['members'][f'run/{native}/prompt.md'] == b'P1 root birth prompt'

    # Unsupported special objects inside run_dir (symlinks and Unix sockets) MUST still hold.
    for idx, kind in enumerate(('symlink', 'socket'), start=1):
        bad_native = _uuid(9901 + idx)
        bad_sid = 'cc-' + bad_native
        bad_tpath = _write_jsonl(slug_dir / f'{bad_native}.jsonl', _claude_records('Bad special', 'Hold'))
        bad_rd = env.host_state / bad_native
        bad_rd.mkdir(parents=True, exist_ok=True)
        (bad_rd / 'prompt.md').write_text('prompt', encoding='utf-8')
        if kind == 'symlink':
            outside = env.root / 'outside-target.txt'
            outside.write_text('keep', encoding='utf-8')
            os.symlink(str(outside), bad_rd / 'escape-link')
        else:
            subprocess.run(
                [sys.executable, '-c', 'import socket; s=socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.bind("extra.sock"); s.close()'],
                cwd=str(bad_rd),
                check=True,
            )
        env.insert_session(bad_sid, engine='claude', transcript_path=str(bad_tpath), run_dir=str(bad_rd))
        env.close_via_x6(bad_sid)
        res_bad = trim.purge_one(bad_sid, require_caller=True, **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}))
        assert res_bad['ok'] is False and res_bad['reason'].startswith('claude_rundir_member_not_regular:')
        assert bad_rd.exists() and bad_tpath.exists()


def test_p3_claude_fifo_deleting_recovery_interruptions_and_substituted_fifo(env):
    """P3 F2: recover interrupted Claude FIFO purges across all unlink phases and refuse substituted FIFOs."""
    from engine.room import Room
    from engine.store import Store

    def _seed_deleting_fifo_case(seed_num: int, *, post_cas_action=None):
        native = _uuid(seed_num)
        sid = 'cc-' + native
        slug_dir = env.claude_projects / f'proj-p3-{seed_num}'
        tpath = _write_jsonl(slug_dir / f'{native}.jsonl', _claude_records(f'P3 {seed_num}', 'Reply'))
        run_dir = env.host_state / native
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / 'prompt.md').write_text(f'prompt-{seed_num}', encoding='utf-8')
        g1_dir = run_dir / 'g000001'
        _spawn_real_channel_generation(g1_dir, stdout_text='out\n', stderr_text='err\n')
        env.insert_session(sid, engine='claude', transcript_path=str(tpath), run_dir=str(run_dir))
        env.close_via_x6(sid)
        fspecs, cspecs, dirs = trim._collect_claude_files(str(tpath), str(run_dir), native_uuid=native)
        apath, asha, disk_entries, chan_entries = trim._build_claude_original(
            sid, {'generation': 1}, fspecs, runtime_channels=cspecs, con=env.con, settings=env.settings,
        )
        members = [e['path'] for e in disk_entries] + [e['path'] for e in chan_entries] + list(dirs)
        with env.store.write('purge') as tx:
            tx.execute(
                "UPDATE purges SET state='deleting', archive_path=?, archive_sha256=?, members_json=?, "
                "started_at='2026-10-01T12:00:00Z', started_by='job:oc-history-sweep' WHERE target=?",
                (str(apath), asha, trim._canonical_json(members), sid),
            )
        if post_cas_action is not None:
            post_cas_action(tpath, run_dir, g1_dir)
        return sid, tpath, run_dir, g1_dir, apath, asha

    # A. Interrupted after deleting CAS BEFORE first unlink -> reopen Store and recover cleanly.
    sid_a, tpath_a, rd_a, _, _, _ = _seed_deleting_fifo_case(9911)
    # B. Interrupted AFTER one regular unlink (stderr.bin gone, FIFO & transcript still present).
    sid_b, tpath_b, rd_b, _, _, _ = _seed_deleting_fifo_case(
        9912, post_cas_action=lambda _t, _rd, g1: (g1 / 'stderr.bin').unlink(),
    )
    # C. Interrupted AFTER FIFO unlink (stdin.fifo gone, regular files still present).
    sid_c, tpath_c, rd_c, _, _, _ = _seed_deleting_fifo_case(
        9913, post_cas_action=lambda _t, _rd, g1: (g1 / 'stdin.fifo').unlink(),
    )

    # Reopen a fresh real Store & Room against the same engine.sqlite3 to exercise cold recovery.
    store_path = env.store.path
    reopened_store = Store.open(store_path)
    reopened_room = Room.over(reopened_store)
    try:
        sw = trim.sweep_purges(**env.sweep_kwargs(store=reopened_store, room=reopened_room))
        recovered_by_target = {r['target']: r for r in sw['recovered']}
        assert set(recovered_by_target) == {sid_a, sid_b, sid_c}
        for sid, tp, rd in ((sid_a, tpath_a, rd_a), (sid_b, tpath_b, rd_b), (sid_c, tpath_c, rd_c)):
            assert recovered_by_target[sid]['outcome'] == 'purged'
            assert not tp.exists() and not rd.exists()
            assert reopened_room.purge(sid)['data']['state'] == 'purged'
        assert any(p.endswith('stderr.bin') for p in recovered_by_target[sid_b]['already_absent'])
        assert any(p.endswith('stdin.fifo') for p in recovered_by_target[sid_c]['already_absent'])

        # D1. Substituted FIFO (new FIFO with different inode after one regular file already unlinked):
        # MUST leave the replacement FIFO intact and leave purges.state honestly in 'deleting'!
        def _swap_fifo_inode(_t, _rd, g1):
            (g1 / 'stderr.bin').unlink()  # partial prior deletion before late FIFO mismatch
            fifo = g1 / 'stdin.fifo'
            orig_ino = os.lstat(fifo).st_ino
            # Create the replacement FIFO beside the original BEFORE replacing so ext4 cannot reuse the freed inode.
            fifo_new = g1 / 'stdin.fifo.new'
            os.mkfifo(fifo_new, 0o600)
            assert os.lstat(fifo_new).st_ino != orig_ino
            os.replace(fifo_new, fifo)

        sid_d1, _, rd_d1, g1_d1, _, _ = _seed_deleting_fifo_case(9914, post_cas_action=_swap_fifo_inode)
        sub_fifo_st = os.lstat(g1_d1 / 'stdin.fifo')
        res_d1 = trim.purge_one(
            sid_d1, require_caller=True,
            **env.sweep_kwargs(store=reopened_store, room=reopened_room, env={'OPENCODE_SESSION_ID': env.caller_id}),
        )
        assert res_d1['ok'] is False and res_d1['reason'].startswith('claude_channel_inode_changed:')
        assert os.lstat(g1_d1 / 'stdin.fifo').st_ino == sub_fifo_st.st_ino
        assert reopened_room.purge(sid_d1)['data']['state'] == 'deleting'

        # D2. Substituted FIFO replaced by a regular file -> refused, replacement intact, stays 'deleting'!
        def _swap_fifo_to_reg(_t, _rd, g1):
            fifo = g1 / 'stdin.fifo'
            fifo.unlink()
            fifo.write_bytes(b'replacement-regular-file')

        sid_d2, _, _, g1_d2, _, _ = _seed_deleting_fifo_case(9915, post_cas_action=_swap_fifo_to_reg)
        res_d2 = trim.purge_one(
            sid_d2, require_caller=True,
            **env.sweep_kwargs(store=reopened_store, room=reopened_room, env={'OPENCODE_SESSION_ID': env.caller_id}),
        )
        assert res_d2['ok'] is False and res_d2['reason'].startswith('claude_channel_changed:')
        assert (g1_d2 / 'stdin.fifo').read_bytes() == b'replacement-regular-file'
        assert reopened_room.purge(sid_d2)['data']['state'] == 'deleting'
    finally:
        reopened_store.close()


def test_p5_neon_real_channels_spawn_and_queue_retained_f2_purge(env):
    """P5 F2: real channels.spawn + queue/retained Neon roots keep failed-capture holds, zero raw originals, and sibling run_dir-only removal."""
    cid = _uuid(9920)
    sid1 = 'agy-' + _uuid(9921)
    sid2 = 'agy-' + _uuid(9922)
    native_files = env.create_neon_native(cid, records=_neon_records('P5 Neon prompt', 'P5 Neon reply'))

    rd1 = env.host_state / 'antigravity' / _uuid(9921)
    rd1.mkdir(parents=True, exist_ok=True)
    (rd1 / 'system-prompt.txt').write_text('Neon prompt 1', encoding='utf-8')
    _spawn_real_channel_generation(rd1 / 'g000001', stdout_text='', stderr_text='n1-err\n')
    _spawn_real_channel_generation(rd1 / 'g000002', stdout_text='n1-g2\n', stderr_text='n1-g2-err\n')
    (rd1 / 'g000001' / 'queue.json').write_text('{"next_seq":2,"watermark":0,"pending":[]}', encoding='utf-8')
    (rd1 / 'g000001' / 'retained').mkdir(parents=True, exist_ok=True)
    (rd1 / 'g000001' / 'retained' / 'tc-p5').write_bytes(b'retained-body-p5')

    rd2 = env.host_state / 'antigravity' / _uuid(9922)
    rd2.mkdir(parents=True, exist_ok=True)
    (rd2 / 'system-prompt.txt').write_text('Neon prompt 2', encoding='utf-8')
    _spawn_real_channel_generation(rd2 / 'g000001', stdout_text='n2-g1\n', stderr_text='n2-err\n')

    scope1 = '/engine-room.slice/agy-9921-g2.scope'
    scope2 = '/engine-room.slice/agy-9922-g1.scope'
    env.set_scope_populated(scope1, 0)
    env.set_scope_populated(scope2, 0)

    # First verify failed/incomplete capture keeps the recorded root and native store untouched!
    bad_transcript = native_files['transcript'].read_text(encoding='utf-8')
    native_files['transcript'].write_text('not-valid-json\n', encoding='utf-8')
    env.insert_session(
        sid1, engine='antigravity', engine_session_id=cid,
        transcript_path=str(native_files['transcript']), run_dir=str(rd1), run_scope=scope1,
        generation=2, drained_generation=2,
    )
    env.insert_session(
        sid2, engine='antigravity', engine_session_id=cid,
        transcript_path=str(native_files['transcript']), run_dir=str(rd2), run_scope=scope2,
        generation=1, drained_generation=1,
    )
    env.close_via_x6(sid1)
    env.close_via_x6(sid2)

    res_fail = trim.purge_one(sid1, require_caller=True, **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}))
    assert res_fail['ok'] is False and res_fail['reason'].startswith('capture_decode_failed:')
    assert rd1.exists() and (rd1 / 'g000001' / 'retained' / 'tc-p5').is_file()
    assert native_files['db'].exists()

    # Restore valid transcript -> final reduced-History capture + readback precedes removal; zero new .tar.gz!
    native_files['transcript'].write_text(bad_transcript, encoding='utf-8')
    originals_before = sorted(Path(env.settings.originals_dir).rglob('*.tar.gz'))
    res_ok1 = trim.purge_one(sid1, require_caller=True, **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}))
    assert res_ok1['ok'] is True and res_ok1['outcome'] == 'purged'
    assert not rd1.exists()
    assert not native_files['db'].exists()
    assert not native_files['brain'].exists()
    assert env.room.purge(sid1)['data']['archive_path'] is None
    assert env.room.history_capture(sid1)['data']['status'] == 'captured'
    assert sorted(Path(env.settings.originals_dir).rglob('*.tar.gz')) == originals_before
    # Sibling rd2 is still present until its own run_dir-only purge runs.
    assert rd2.exists()

    res_ok2 = trim.purge_one(sid2, require_caller=True, **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}))
    assert res_ok2['ok'] is True and res_ok2['outcome'] == 'purged'
    assert not rd2.exists()
    assert env.room.purge(sid2)['data']['state'] == 'purged'
    assert sorted(Path(env.settings.originals_dir).rglob('*.tar.gz')) == originals_before


def test_p6_p7_claude_fifo_original_restore_and_unrelated_locality(env):
    """P6/P7 F2: restore purged FIFO-layout Claude original without reviving FIFO while unrelated roots stay byte/inode identical."""
    # Eligible closed session with real channels.spawn layout and legitimately empty retired stdout.
    native = _uuid(9931)
    sid = 'cc-' + native
    slug_dir = env.claude_projects / 'proj-p6-restore'
    tpath = _write_jsonl(slug_dir / f'{native}.jsonl', _claude_records('P6 restore user', 'P6 restore reply'))
    run_dir = env.host_state / native
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / 'prompt.md').write_text('P6 restore prompt', encoding='utf-8')
    _spawn_real_channel_generation(run_dir / 'g000001', stdout_text='old-bytes\n', stderr_text='g1-err\n')
    with open(run_dir / 'g000001' / 'stdout.bin', 'r+b') as handle:
        os.ftruncate(handle.fileno(), 0)
    _spawn_real_channel_generation(run_dir / 'g000002', stdout_text='g2-bytes\n', stderr_text='g2-err\n')

    # Unrelated protected open session + unrecorded sibling directory on disk.
    prot_native = _uuid(9932)
    prot_sid = 'cc-' + prot_native
    prot_tpath = _write_jsonl(slug_dir / f'{prot_native}.jsonl', _claude_records('Protected', 'Keep'))
    prot_rd = env.host_state / prot_native
    prot_rd.mkdir(parents=True, exist_ok=True)
    (prot_rd / 'prompt.md').write_text('Protected prompt', encoding='utf-8')
    _spawn_real_channel_generation(prot_rd / 'g000001', stdout_text='protected-out\n', stderr_text='protected-err\n')
    prot_out_st = os.lstat(prot_rd / 'g000001' / 'stdout.bin')
    prot_fifo_st = os.lstat(prot_rd / 'g000001' / 'stdin.fifo')
    prot_t_st = os.lstat(prot_tpath)

    unrec_rd = env.host_state / 'unrecorded-root'
    unrec_rd.mkdir(parents=True, exist_ok=True)
    unrec_file = unrec_rd / 'stdout.bin'
    unrec_file.write_bytes(b'unrecorded-keep')
    unrec_st = os.lstat(unrec_file)

    env.insert_session(sid, engine='claude', transcript_path=str(tpath), run_dir=str(run_dir), generation=2, drained_generation=2)
    env.insert_session(prot_sid, engine='claude', transcript_path=str(prot_tpath), run_dir=str(prot_rd), generation=1, drained_generation=1)
    env.close_via_x6(sid)
    # prot_sid stays open (ineligible for F2).

    res = trim.purge_one(sid, require_caller=True, **env.sweep_kwargs(env={'OPENCODE_SESSION_ID': env.caller_id}))
    assert res['ok'] is True and res['outcome'] == 'purged'
    assert not run_dir.exists() and not tpath.exists()

    # Protected open root & unrecorded root remain byte-for-byte and inode-for-inode identical!
    assert os.lstat(prot_rd / 'g000001' / 'stdout.bin').st_ino == prot_out_st.st_ino
    assert (prot_rd / 'g000001' / 'stdout.bin').read_bytes() == b'protected-out\n'
    assert os.lstat(prot_rd / 'g000001' / 'stdin.fifo').st_ino == prot_fifo_st.st_ino
    assert os.lstat(prot_tpath).st_ino == prot_t_st.st_ino
    assert os.lstat(unrec_file).st_ino == unrec_st.st_ino and unrec_file.read_bytes() == b'unrecorded-keep'

    # Restore via real restore_purged: regular files back (incl. 0-byte g1 stdout), ZERO FIFOs revived!
    restored = trim.restore_purged(
        sid,
        con=env.con,
        settings=env.settings,
        sources=history.Sources(projects=env.claude_projects, room=env.room),
        host=_FakeHost(env.host_state),
        room=env.room,
        store=env.store,
        env={'OPENCODE_SESSION_ID': env.caller_id},
        require_caller=True,
    )
    assert restored['conversations'][0]['outcome'] == 'restored'
    assert env.room.purge(sid)['data']['state'] == 'restored'
    assert tpath.is_file()
    assert (run_dir / 'prompt.md').read_text(encoding='utf-8') == 'P6 restore prompt'
    assert (run_dir / 'g000001' / 'stdout.bin').read_bytes() == b''
    assert (run_dir / 'g000002' / 'stdout.bin').read_bytes() == b'g2-bytes\n'
    assert not (run_dir / 'g000001' / 'stdin.fifo').exists()
    assert not (run_dir / 'g000002' / 'stdin.fifo').exists()

    # Automatic sweep on restored row skips/holds it and touches neither restored files nor unrelated roots.
    rep_sw = trim.sweep_purges(**env.sweep_kwargs())
    assert rep_sw['planned'] == [] and rep_sw['purged'] == []
    assert env.room.purge(sid)['data']['state'] == 'restored'
    assert (run_dir / 'g000002' / 'stdout.bin').read_bytes() == b'g2-bytes\n'
    assert (prot_rd / 'g000001' / 'stdout.bin').read_bytes() == b'protected-out\n'
    assert unrec_file.read_bytes() == b'unrecorded-keep'


