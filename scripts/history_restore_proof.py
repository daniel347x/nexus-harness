#!/usr/bin/env python3
"""U6 real-original round trip and bulk import, entirely in disposable WSL scratch.

Run this file (not an oc.sh verb) with --census PATH to the completed read-only
census.json. Tool invocations always use this checkout's oc.sh. No native model
work is launched, no credential is copied, and only recorded scratch pids stop.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[1]
RECEIPTS = Path('/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/receipts')
LIBRARY = Path('/mnt/e/__daniel347x/__Files/ManagerLibrary/history')
MISSING = {'__missing_json_field__': True}


class ProofHalt(RuntimeError):
    """A missing/damaged original or a refusal naming material the original lacks."""


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(',', ':'))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=True) + '\n', encoding='utf-8')


def git(*args):
    return subprocess.check_output(['git', '-C', str(REPO), *args], text=True).strip()


def json_delta(expected, actual, path='$'):
    """Independent exact-JSON comparison; never imports the restore's verifier."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        rows = []
        for key in sorted(expected.keys() | actual.keys()):
            if key not in expected or key not in actual:
                rows.append({'path': path + '.' + key, 'expected': expected.get(key, MISSING),
                             'actual': actual.get(key, MISSING)})
            else:
                rows.extend(json_delta(expected[key], actual[key], path + '.' + key))
        return rows
    if isinstance(expected, list) and isinstance(actual, list):
        rows = []
        if len(expected) != len(actual):
            rows.append({'path': path + '.length', 'expected': len(expected), 'actual': len(actual)})
        for index in range(min(len(expected), len(actual))):
            rows.extend(json_delta(expected[index], actual[index], f'{path}[{index}]'))
        return rows
    return [] if canonical(expected) == canonical(actual) else [{'path': path, 'expected': expected, 'actual': actual}]


def field(value, path):
    for component in path.split('.'):
        if not isinstance(value, dict) or component not in value:
            return MISSING
        value = value[component]
    return value


def check(name, expected, actual):
    return {'name': name, 'expected': expected, 'actual': actual, 'ok': canonical(expected) == canonical(actual)}


def listing(directory):
    path = Path(directory)
    if not path.exists():
        return {'exists': False, 'entries': []}
    return {'exists': True, 'entries': sorted(p.name for p in path.iterdir())}


def _missing_path(parts, original):
    """Return dotted path if parts names a field genuinely absent in original, else None."""
    if not parts or parts[0] not in ('info', 'messages', 'location'):
        return None
    value = {'info': original['info'], 'messages': original['messages'],
             'location': original['info'].get('location')}
    for part in parts:
        try:
            key = int(part) if isinstance(part, int) or (isinstance(part, str) and part.isdigit()) else part
            value = value[key]
        except (KeyError, IndexError, TypeError):
            return '.'.join(str(p) for p in parts)
    return None


def _structured_missing_field(body, original):
    """Read structured validation issues/paths if OpenCode returns them, before text fallback."""
    if not isinstance(body, dict):
        return None
    for key in ('issues', 'errors', 'details'):
        items = body.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            path = item.get('path')
            if isinstance(path, list) and path:
                hit = _missing_path(path, original)
                if hit:
                    return hit
            elif isinstance(path, str) and path:
                hit = _missing_path(re.findall(r'[A-Za-z_][A-Za-z_0-9]*|\d+', path), original)
                if hit:
                    return hit
    return None


def lacking_field(body, original):
    """Keep a schema refusal naming a genuinely absent field in the HALT class.

    Prefers structured validation issue paths when present; falls back to Effect Schema's text-only
    error diagnostic when OpenCode returns only a rendered message string.
    """
    structured = _structured_missing_field(body, original)
    if structured:
        return structured
    text = json.dumps(body, ensure_ascii=True)
    if not re.search(r'missing|required|undefined', text, re.I):
        return None
    for match in re.findall(r'\b(?:info|messages|location)(?:\.[A-Za-z_][A-Za-z_0-9]*|\[\d+\])+', text):
        parts = re.findall(r'[A-Za-z_][A-Za-z_0-9]*|\d+', match)
        if _missing_path(parts, original):
            return match
    # Effect schema diagnostics also render paths as ["info"]["tokens"].
    for group in re.findall(r'(?:\["[^"\]]+"\])+', text.replace('\\"', '"')):
        parts = re.findall(r'\["([^"\]]+)"\]', group)
        hit = _missing_path(parts, original)
        if hit:
            return hit
    return None


class Proof:
    def __init__(self, args):
        self.args, self.started = args, time.time()
        self.commit, self.tree, self.status = git('rev-parse', 'HEAD'), git('rev-parse', 'HEAD^{tree}'), git('status', '--porcelain')
        if self.status:
            raise RuntimeError('proof requires a clean committed worktree')
        self.receipts = Path(args.receipts).resolve()
        assert self.receipts.is_relative_to(RECEIPTS.resolve())
        self.receipts.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.census = json.loads(Path(args.census).read_text())
        if self.census['failures']:
            raise ProofHalt('census contains damaged/missing originals; ask Dan before a round trip')
        self.catalog = {r['key']: r for r in self.census['originals']}
        self.select_originals()
        self.real_home = Path.home()
        self.live_socket = Path(f'/tmp/opencode/cc-{os.getuid()}/host.sock')
        self.live_archive = self.real_home / '.local/state/opencode-companion/history/archive.sqlite3'
        self.root = Path(tempfile.mkdtemp(prefix='u6-proof.', dir='/tmp/opencode'))
        self.home = self.root / 'home'
        self.state_root = self.home / '.local/state/opencode-companion/claude-headless'
        self.host_socket = self.root / 'host.sock'
        self.archive_path = self.root / 'history/archive.sqlite3'
        self.export_dir = self.root / 'exports'
        self.originals_dir = self.export_dir / 'full-originals'
        self.processes, self.host_starts, self.commands, self.copies = [], [], [], {}
        self.documents, self.findings = {}, []
        self.live_before = self.live_after = None
        self.image_hashes = {str(p): digest(p) for p in LIBRARY.glob('session-history-*.jsonl.gz')}
        self.binary = self.real_home / '.opencode/bin/opencode'
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            self.port = probe.getsockname()[1]
        assert self.port not in (4096, 4097, 4098)
        self.base, self.password = f'http://127.0.0.1:{self.port}', secrets.token_urlsafe(24)
        # An allowlisted environment, not a copy of Dan's account/credential env.
        self.env = {key: os.environ[key] for key in ('PATH', 'LANG', 'LC_ALL', 'TZ', 'WSL_DISTRO_NAME') if key in os.environ}
        self.env.update(HOME=str(self.home), XDG_CONFIG_HOME=str(self.root / 'opencode/config'),
            XDG_DATA_HOME=str(self.root / 'opencode/data'), XDG_STATE_HOME=str(self.root / 'opencode/state'),
            XDG_CACHE_HOME=str(self.root / 'opencode/cache'), TMPDIR=str(self.root / 'tmp'),
            OPENCODE_BASE=self.base, OPENCODE_PASSWORD=self.password,
            OC_CLAUDE_HOST_SOCKET=str(self.host_socket), OC_TELEMETRY_DIR=str(self.root / 'telemetry'),
            OC_SESSION_HISTORY_CONFIG=str(self.root / 'history-config.json'), PYTHONDONTWRITEBYTECODE='1',
            OC_PY=sys.executable, WORKFLOWY_MCP_HTTP_DIAL_HOST='127.0.0.1', WORKFLOWY_BROKER_TOKEN='proof-no-workflowy')
        for name in ('home', 'tmp', 'history', 'exports', 'originals', 'library', 'telemetry',
                     'opencode/config/opencode', 'opencode/data', 'opencode/state', 'opencode/cache'):
            (self.root / name).mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.root / 'opencode/config/opencode/opencode.json').write_text('{}\n')
        paths = {'archive_path': str(self.archive_path), 'export_dir': str(self.export_dir),
                 'originals_dir': str(self.originals_dir), 'lock_dir': str(self.root / 'locks'),
                 'library_dir': str(self.root / 'library')}
        write_json(self.root / 'history-config.json', {**paths, 'trim_enabled': False})

    def select_originals(self):
        self.oc_keys = []
        self.cc_key = self.args.claude_key or min((r for r in self.catalog.values() if r['backend'] == 'claude'), key=lambda r: r['bytes'])['key']
        if self.args.claude_only:   # the Claude path alone: no OpenCode round trip or bulk import
            return
        oc = {k: r for k, r in self.catalog.items() if r['backend'] == 'opencode'}
        preferred = self.args.opencode_key
        if preferred not in oc:
            preferred = next(k for k, r in oc.items() if not r['parent'] and any(c['parent'] == k.split(':')[1] for c in oc.values()))

        def visit(key):
            self.oc_keys.append(key)
            for child in sorted(k for k, r in oc.items() if r['parent'] == key.split(':')[1]):
                visit(child)
        visit(preferred)
        assert len(self.oc_keys) >= 2 and not oc[preferred]['parent']

    def setup_imports(self):
        # Both the driver and each CLI see scratch values BEFORE importing oc_client.
        os.environ.update(self.env)
        assert os.environ['OPENCODE_BASE'] == self.base and os.environ['OC_CLAUDE_HOST_SOCKET'] == str(self.host_socket)
        sys.path.insert(0, str(REPO / 'scripts'))
        global oc_client, history, Client
        import oc_client
        import oc_history as history
        from claude_headless.client import Client
        assert oc_client.OPENCODE_BASE == self.base
        self.host = Client(self.host_socket)
        self.originals = {key: self.copy_original(key) for key in [*self.oc_keys, self.cc_key]}
        self.proof_keys = [*self.oc_keys, *self.originals[self.cc_key]['manifest']['witnesses']]
        self.settings = history.oc_history_settings.load()

    def copy_original(self, key):
        row = self.catalog[key]
        source = Path(row['path'])
        target = self.originals_dir / source.parent.name / source.name
        if key not in self.copies:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            before = digest(source)
            assert before == row['sha256']
            shutil.copyfile(source, target)
            target.chmod(0o400)
            assert digest(target) == before
            self.copies[key] = {'key': key, 'library_path': str(source), 'bytes': source.stat().st_size,
                                'sha256': before, 'scratch_path': str(target), 'scratch_sha256': digest(target)}
        try:
            return history.read_original(target)
        except history.OriginalUnusable as error:
            raise ProofHalt(str(error)) from error

    def cli(self, arguments, label):
        assert self.env['OPENCODE_BASE'] == self.base and self.env['OC_CLAUDE_HOST_SOCKET'] == str(self.host_socket)
        prefix = self.receipts / 'commands' / label
        prefix.parent.mkdir(parents=True, exist_ok=True)
        command = ['bash', str(REPO / 'scripts/oc.sh'), 'history', *arguments]
        started = time.time()
        with prefix.with_suffix('.stdout').open('wb') as out, prefix.with_suffix('.stderr').open('wb') as err:
            completed = subprocess.run(command, cwd=self.root, env=self.env, stdout=out, stderr=err)
        text = prefix.with_suffix('.stdout').read_text()
        value = json.loads(text.splitlines()[-1]) if text.splitlines() else {}
        run = {'command': command, 'exit': completed.returncode, 'result': value, 'started_at': started,
               'ended_at': time.time(), 'stdout': str(prefix.with_suffix('.stdout')), 'stderr': str(prefix.with_suffix('.stderr'))}
        self.commands.append(run)
        if any(c.get('original_verdict') in ('missing', 'damaged') for c in value.get('conversations', [])):
            raise ProofHalt('restore found unusable original: ' + canonical(value))
        return run

    def preflight(self):
        code = '''import json, os, sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import oc_client, oc_backend, oc_history, oc_history_settings
root = Path(sys.argv[2]).resolve()
s = oc_history_settings.load()
keys = set(oc_history_settings._PATH_KEYS) | {'originals_dir','item_favorites_dir','item_favorites_lock','app_marks_dir','cutover_dir'}
paths = {k: str(getattr(s,k)) for k in sorted(keys)}
for name in oc_history_settings.MARK_FILES:
    paths['mark_path(' + name + ')'] = s.mark_path(name)
    paths['mark_lock(' + name + ')'] = s.mark_lock(name)
paths['Sources.projects'] = str(oc_history.Sources().projects)
for p in paths.values(): assert Path(p).resolve().is_relative_to(root), p
assert not s.trim_enabled
assert oc_client.OPENCODE_BASE == os.environ['OPENCODE_BASE'] == sys.argv[3]
assert str(oc_backend.host_socket()) == os.environ['OC_CLAUDE_HOST_SOCKET'] == str(root/'host.sock')
print(json.dumps(paths))
'''
        paths = json.loads(subprocess.check_output([sys.executable, '-c', code, str(REPO / 'scripts'), str(self.root), self.base], env=self.env, cwd=self.root, text=True))
        self.paths = paths
        for p in (self.archive_path, self.state_root, Path(self.env['XDG_DATA_HOME'])):
            assert p.resolve().is_relative_to(self.root.resolve())
        from opencode_server import inotify_instances
        used, limit = inotify_instances()
        self.inotify = {'used': used, 'limit': limit, 'headroom': limit - used}
        assert not limit or limit - used >= 8

    def live_snapshot(self):
        # The live endpoint is never passed to any other call site/method.
        client = Client(self.live_socket)
        health = client.call('health')
        state = client.call('state', execution_id=self.cc_key.removeprefix('claude:'))
        con = sqlite3.connect(self.live_archive.resolve().as_uri() + '?mode=ro', uri=True)
        con.row_factory = sqlite3.Row
        try:
            rows = {key: dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone()) for key in self.proof_keys}
        finally:
            con.close()
        assert state.get('archived'), 'Claude proof id is not a live-host tombstone'
        return {'L1': {k: health[k] for k in ('host_pid', 'state_root')},
                'L2': {'key': self.cc_key, 'archived': state['archived'], 'forget_pending': state.get('forget_pending')}, 'L3': rows}

    def start_server(self):
        out = (self.receipts / 'scratch-opencode.log').open('ab')
        process = subprocess.Popen([str(self.binary), 'serve', '--hostname', '127.0.0.1', '--port', str(self.port)],
            env=self.env, cwd=self.root, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        out.close()
        self.processes.append(process)
        self.server = process
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError('scratch OpenCode exited; see scratch-opencode.log')
            try:
                status, value = oc_client.oc_request('GET', '/api/info', timeout=2)
                if status == 200 and value.get('version'):
                    self.server_info = value
                    return
            except OSError:
                pass
            time.sleep(.1)
        raise RuntimeError('scratch server did not become ready; no live fallback')

    def host_observations(self):
        """Observe current open escalations through the retained singular IPC, preserving the proof shape."""
        execution = self.cc_key.removeprefix('claude:')
        state = self.host.call('state', execution_id=execution)
        incidents = []
        for incident_id in state.get('pending_escalations') or []:
            incident = self.host.call('incident', execution_id=execution, incident_id=incident_id)
            if incident is not None:
                incidents.append(incident)
        recoveries = self.host.call('recoveries', execution_id=execution)
        return {'incidents': incidents, 'recoveries': recoveries}

    def start_host(self):
        out = (self.receipts / 'scratch-host.log').open('ab')
        process = subprocess.Popen([sys.executable, str(REPO / 'scripts/claude_host.py'),
            '--socket-path', str(self.host_socket), '--state-root', str(self.state_root), 'serve'],
            env=self.env, cwd=self.root, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        out.close()
        self.processes.append(process)
        self.host_process = process
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError('scratch host exited; see scratch-host.log')
            try:
                health = self.host.call('health')
                if health['host_pid'] == process.pid:
                    assert health['socket_path'] == str(self.host_socket) and health['state_root'] == str(self.state_root)
                    self.host_starts.append({'health': health, **self.host_observations()})
                    return
            except (OSError, RuntimeError):
                pass
            time.sleep(.1)
        raise RuntimeError('scratch host did not bind; no live fallback')

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.terminate()  # only the Popen pid recorded by this driver
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=15)

    def rows(self, keys):
        con = sqlite3.connect(self.archive_path.resolve().as_uri() + '?mode=ro', uri=True)
        con.row_factory = sqlite3.Row
        try:
            return {key: dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone()) for key in keys}
        finally:
            con.close()

    def image_checks(self, keys, name):
        rows, found, headers = self.rows(keys), {}, {}
        for path in self.export_dir.glob('session-history-*.jsonl.gz'):
            with gzip.open(path, 'rt', encoding='utf-8') as source:
                for line in source:
                    value = json.loads(line)
                    if value['type'] == 'header':
                        headers[str(path)] = value
                    elif value['type'] == 'session' and value['key'] in rows:
                        found[value['key']] = {'pruned_at': value['pruned_at'], 'archived_at': value['archived_at'],
                            'through': headers[str(path)]['through'], 'path': str(path)}
        return [check(name + ':' + key, True, key in found and found[key]['pruned_at'] is None and
                      found[key]['through'] >= rows[key]['archived_at']) for key in keys], found

    def oc_checks(self, original):
        expected, messages = original['info'], original['messages']
        try:
            status, live = oc_client.oc_request('GET', '/api/session/' + expected['id'])
            if status != 200:
                return [check('O1', 200, status)], {'refusal': live}, []
            actual = oc_client.oc_messages(expected['id'])
        except oc_client.OpenCodeError as error:
            return [check('O1', 200, error.status)], {'refusal': str(error)}, []
        wanted_ids, actual_ids = [m['id'] for m in messages], [m['id'] for m in actual]
        delta = json_delta(messages, actual, '$.messages') if canonical(messages) != canonical(actual) else []
        summary = lambda rows: {'messages': len(rows), 'canonical_sha256': hashlib.sha256(canonical(rows).encode()).hexdigest()}
        important = ('title', 'agent', 'model', 'metadata', 'cost', 'tokens', 'time.created', 'time.idle', 'outcome')
        expected_fields, actual_fields = ({p: field(value, p) for p in important} for value in (expected, live))
        checks = [check('O1', {'http_status': 200, **{k: expected.get(k) for k in ('id', 'parentID')}},
                       {'http_status': status, **{k: live.get(k) for k in ('id', 'parentID')}}),
                  check('O2', wanted_ids, actual_ids), check('O3', summary(messages), summary(actual)),
                  check('O4', expected_fields, actual_fields)]
        differences = json_delta(expected, live, '$.info')
        return checks, {'session_info_differences': differences, 'message_differences': delta,
                        'required_info_differences': json_delta(expected_fields, actual_fields, '$.info')}, actual

    def targets(self):
        original = self.originals[self.cc_key]
        targets = []
        for name, data in original['members'].items():
            if name in ('manifest.json', 'host-record.json'):
                continue
            pieces = name.split('/')
            path = (self.home / '.claude/projects' if pieces[0] == 'projects' else self.state_root).joinpath(*pieces[1:])
            targets.append((name, path, data))
        return targets

    def snapshot(self, keys, *, claude=False):
        images = {p.name: {'inode': p.stat().st_ino, 'bytes': p.stat().st_size, 'mtime_ns': p.stat().st_mtime_ns,
                          'sha256': digest(p)} for p in self.export_dir.glob('session-history-*.jsonl.gz')}
        result = {'rows': self.rows(keys), 'images': images}
        if claude:
            result['targets'] = {str(p): {'inode': p.stat().st_ino, 'bytes': p.stat().st_size,
                'mtime_ns': p.stat().st_mtime_ns, 'mode': p.stat().st_mode & 0o777, 'sha256': digest(p)} for _, p, _ in self.targets() if p.exists()}
            state = self.host.call('state', execution_id=self.cc_key.removeprefix('claude:'))
            result['host_record'] = {k: v for k, v in state.items() if k not in (
                'reconnect_policy', 'supervision_attention', 'last_synthetic_result')}
        else:
            result['sessions'] = {key: {'updated': oc_client.oc_session(key.split(':')[1])['time']['updated'],
                'messages': len(oc_client.oc_messages(key.split(':')[1]))} for key in keys}
        return result

    def recapture(self, keys, before, label, name):
        run = self.cli(['archive', '--session', *keys], label)
        after = self.rows(keys)
        checks = [check(name + ':written', sorted(keys), sorted(run['result'].get('written', [])))]
        checks.extend(check(name + ':body:' + key,
            [before[key]['body_sha256'], before[key]['archive_version']], [after[key]['body_sha256'], after[key]['archive_version']]) for key in keys)
        return checks, run

    def no_op(self, key, keys, label, name, *, claude=False):
        before = self.snapshot(keys, claude=claude)
        run = self.cli(['restore', key], label)
        after = self.snapshot(keys, claude=claude)
        checks = [check(name + ':exit', 0, run['exit']), check(name + ':outcomes', True,
            all(c['outcome'] == 'already-restored' for c in run['result'].get('conversations', []))),
            check(name + ':snapshot', before, after)]
        return checks, {'run': run, 'before': before, 'after': after, 'equal': before == after}

    def atomic_negative_control(self):
        """An intentional duplicate native message id must abort the whole Created-event commit."""
        original = self.originals[self.oc_keys[0]]
        info, messages = original['info'], original['messages']
        assert messages, 'the atomic negative control needs a nonempty real original'
        # The original stays read-only; only this POST's in-memory message list is invalid.
        status, body = oc_client.oc_import_session(info, messages + [copy.deepcopy(messages[0])], info['location']['directory'])
        after_status, after = oc_client.oc_request('GET', '/api/session/' + info['id'])
        self.atomic_control = {'intentional_mutation': 'duplicate the first original message id inside the request only',
            'http_status': status, 'body': body, 'session_status_after': after_status,
            'check': check('atomic-per-session', True, status >= 400 and after_status == 404),
            'source': 'transfer.ts:107-150 commit callback; bus.ts:318-403 projection and callback inside db.transaction'}

    def prove_opencode(self):
        dirs = sorted({self.originals[k]['info']['location']['directory'] for k in self.oc_keys})
        before_dirs = {p: listing(p) for p in dirs}
        before = self.rows(self.oc_keys)
        self.atomic_negative_control()
        first = self.cli(['restore', self.oc_keys[0]], 'opencode-restore')
        after = self.rows(self.oc_keys)
        image_checks, images = self.image_checks(self.oc_keys, 'O6')
        recapture, archived = self.recapture(self.oc_keys, before, 'opencode-recapture', 'O7')
        noop_checks, noop = self.no_op(self.oc_keys[0], self.oc_keys, 'opencode-rerun', 'O8')
        after_dirs = {p: listing(p) for p in dirs}
        self.o9 = before_dirs == after_dirs
        for key in self.oc_keys:
            checks, differences, _ = self.oc_checks(self.originals[key])
            checks += [check('restore-exit', 0, first['exit']), check('O5', True,
                after[key]['pruned_at'] is None and after[key]['archived_at'] > max(before[key]['archived_at'], before[key]['pruned_at'] or 0))]
            checks += [c for c in image_checks if c['name'].endswith(key)] + recapture + noop_checks
            checks += [check('O9', before_dirs, after_dirs), self.atomic_control['check']]
            self.documents[key] = {'key': key, 'original': self.copies[key], 'checks': checks,
                'differences': differences, 'first_restore': first, 'recapture': archived, 'noop': noop,
                'images': images, 'atomic_negative_control': self.atomic_control,
                'location_listing_before': before_dirs, 'location_listing_after': after_dirs}

    def claude_checks(self, before, label):
        """Independent C1-C7, with C4's already-NULL row equality per the Leg 2 ruling."""
        original = self.originals[self.cc_key]
        checks = []
        for name, path, data in self.targets():
            actual = {'sha256': digest(path) if path.is_file() else None,
                      'mode': path.stat().st_mode & 0o777 if path.exists() else None}
            checks.append(check('C1:' + name, {'sha256': hashlib.sha256(data).hexdigest(), 'mode': 0o600}, actual))
            witness = original['transcripts'].get(name)
            if witness:
                checks.append(check('C2:' + name, witness['mtime_ns'], path.stat().st_mtime_ns if path.exists() else None))
        record = original['record']
        state = self.host.call('state', execution_id=record['execution_id'])
        expected_run = self.state_root / record['native_uuid'] / Path(record['run_dir']).name
        main = next(str(path) for name, path, _ in self.targets() if name.startswith('projects/') and len(name.split('/')) == 3)
        expected = {'archived': None, 'forget_pending': None, 'state': 'exited', 'owner': 'gone',
                    'run_dir': str(expected_run), 'native_transcript_path_expected': main,
                    **{k: record.get(k) for k in ('program', 'labels', 'socket', 'cwd', 'generation')}}
        checks.append(check('C3:state', expected, {k: state.get(k) for k in expected}))
        # An original without its run folder (gone before the trim) restores none: no prompt, so the host can never
        # resume or fork it, as with every other record whose run folder is gone.
        checks.append(check('C3:prompt', original.get('run_folder', True), (expected_run / 'prompt.md').is_file()))
        from claude_headless.host import refuse_archived
        try:
            refuse_archived(state)
            refused = False
        except ValueError:
            refused = True
        checks.append(check('C3:refuse_archived', False, refused))
        keys = list(original['manifest']['witnesses'])
        after = self.rows(keys)
        for key in keys:
            if before[key]['pruned_at'] is None:
                c4 = check('C4:' + key, before[key], after[key])
                c4['rule'] = 'already-null: every row column unchanged'
            else:
                c4 = check('C4:' + key, True, after[key]['pruned_at'] is None and
                    after[key]['archived_at'] > max(before[key]['archived_at'], before[key]['pruned_at']))
                c4['rule'] = 'previously-pruned: cleared and clock advanced'
            c4['before_clocks'] = {name: before[key][name] for name in ('pruned_at', 'archived_at')}
            c4['after_clocks'] = {name: after[key][name] for name in ('pruned_at', 'archived_at')}
            checks.append(c4)
        image_checks, images = self.image_checks(keys, 'C5')
        checks += image_checks
        recapture, archived = self.recapture(keys, before, label + '-recapture', 'C6')
        checks += recapture
        noop_checks, noop = self.no_op(self.cc_key, keys, label + '-rerun', 'C7', claude=True)
        checks += noop_checks
        return {'checks': checks, 'state': state, 'images': images, 'recapture': archived,
                'noop': noop, **self.host_observations()}

    def prove_claude(self):
        original = self.originals[self.cc_key]
        keys = list(original['manifest']['witnesses'])
        before = self.rows(keys)
        first = self.cli(['restore', self.cc_key], 'claude-A-restore')
        phase_a = self.claude_checks(before, 'claude-A')
        phase_a['restore'] = first
        phase_a['checks'].append(check('A:restore-exit', 0, first['exit']))
        self.stop(self.host_process)
        self.start_host()
        state = self.host.call('state', execution_id=original['record']['execution_id'])
        observations = self.host_observations()
        phase_a['reconstruction'] = {'state': state, **observations}
        # A restart marks a restored record without its run folder session_directory_missing, as the host already
        # marks every record whose run folder is gone (history, never resumed); nothing needs attention either way.
        folderless = not original.get('run_folder', True)
        phase_a['checks'].append(check('C8', [False, folderless], [bool(state.get('protocol_attention')), bool(state.get('session_directory_missing'))]))
        for path in (state['run_dir'], state['native_transcript_path_expected']):
            assert Path(path).resolve().is_relative_to(self.root.resolve())
        forgotten = self.host.call('forget', execution_ids=[original['record']['execution_id']])
        while True:
            progress = self.host.call('health')['forget']
            if progress['status'] in ('complete', 'failed'):
                break
            time.sleep(.05)
        assert progress['status'] == 'complete' and all(not path.exists() for _, path, _ in self.targets())
        con = history.open_archive(self.archive_path)
        try:
            history._mark_pruned(con, keys)  # scratch only, as prune's observe loop does
        finally:
            con.close()
        before_b = self.rows(keys)
        second = self.cli(['restore', self.cc_key], 'claude-B-restore')
        phase_b = self.claude_checks(before_b, 'claude-B')
        phase_b.update(restore=second, forget={'admission': forgotten, 'completion': progress})
        phase_b['checks'].append(check('C9:from', 'tombstone', second['result']['conversations'][0].get('host', {}).get('from')))
        phase_b['checks'].append(check('B:restore-exit', 0, second['exit']))
        self.documents[self.cc_key] = {'key': self.cc_key, 'original': self.copies[self.cc_key], 'phase_A': phase_a,
            'phase_B': phase_b, 'checks': phase_a['checks'] + phase_b['checks']}

    def two_terminal_runs(self):
        evidence = {}
        pairs = [] if self.args.claude_only else [(self.oc_keys[0], self.oc_keys, False)]
        for key, keys, claude in pairs + [(self.cc_key, list(self.originals[self.cc_key]['manifest']['witnesses']), True)]:
            before = self.snapshot(keys, claude=claude)
            runs = []
            for index in range(2):
                prefix = self.receipts / 'commands' / f'two-terminal-{key.replace(":", "-")}-{index}'
                out, err = prefix.with_suffix('.stdout').open('wb'), prefix.with_suffix('.stderr').open('wb')
                process = subprocess.Popen(['bash', str(REPO / 'scripts/oc.sh'), 'history', 'restore', key],
                    cwd=self.root, env=self.env, stdout=out, stderr=err, stdin=subprocess.DEVNULL)
                self.processes.append(process)
                runs.append((process, out, err, prefix))
            answers = []
            for process, out, err, prefix in runs:
                code = process.wait()
                out.close()
                err.close()
                answer = json.loads(prefix.with_suffix('.stdout').read_text().splitlines()[-1])
                answers.append({'exit': code, 'result': answer})
            after = self.snapshot(keys, claude=claude)
            evidence[key] = {'runs': answers, 'checks': [check('two-terminal-outcomes', True,
                all(r['exit'] == 0 and all(c['outcome'] in ('restored', 'already-restored') for c in r['result']['conversations']) for r in answers)),
                check('two-terminal-noop', before, after)]}
        self.two_terminals = evidence

    def bulk_import(self):
        if not self.o9:
            self.bulk = {'skipped': 'O9 did not hold; bulk import is not authorized', 'counts': {}, 'non_ok': []}
            write_json(self.receipts / 'bulk-opencode.json', self.bulk)
            return
        rows = {k: r for k, r in self.catalog.items() if r['backend'] == 'opencode'}

        def depth(key):
            parent = rows[key]['parent']
            return 0 if not parent else depth('opencode:' + parent) + 1
        order = sorted(rows, key=lambda k: (depth(k), k))
        directories, largest = set(), {'messages_json_bytes': 0, 'post_body_bytes': 0}
        for key in order:
            original = self.copy_original(key)
            directory = original['info']['location']['directory']
            directories.add(directory)
            size = len(original['members']['messages.json'])
            post_size = len(json.dumps({'info': original['info'], 'messages': original['messages'],
                                       'location': {'directory': directory}}).encode('utf-8'))
            if size > largest['messages_json_bytes']:
                largest.update(key=key, messages_json_bytes=size)
            largest['post_body_bytes'] = max(largest['post_body_bytes'], post_size)
        before = {p: listing(p) for p in sorted(directories)}
        outcomes, counts = [], {'ok': 0, 'differences': 0, 'refusal': 0}
        self.bulk = {'commit': self.commit, 'tree': self.tree, 'status': self.status,
            'started_at': time.time(), 'scratch_server': self.base, 'order': order,
            'ok_rule': 'O1-O4 all pass; allowed session-info-only import differences are retained, not material mismatches',
            'counts': counts, 'originals': outcomes, 'non_ok': [], 'largest_request': largest,
            'location_listing_before': before}
        for index, key in enumerate(order):
            original = self.copy_original(key)
            info = original['info']
            status, body = oc_client.oc_import_session(info, original['messages'], info['location']['directory'])
            entry = {'key': key, 'original': self.copies[key], 'http_status': status}
            if status >= 400 and status != 409:
                entry.update(outcome='refusal', body=body, classification='U7-blocking import behaviour')
                missing = lacking_field(body, original)
                if missing:
                    entry.update(classification='HALT', missing_field=missing)
                counts['refusal'] += 1
            else:
                checks, differences, _ = self.oc_checks(original)
                entry.update(checks=checks, **differences)
                entry['outcome'] = 'ok' if all(c['ok'] for c in checks) else 'differences'
                entry['classification'] = 'non-blocking session-info import differences only' if entry['outcome'] == 'ok' else 'U7-blocking round-trip mismatch'
                counts[entry['outcome']] += 1
            outcomes.append(entry)
            if entry['outcome'] != 'ok':
                self.bulk['non_ok'].append(entry)
            if entry.get('classification') == 'HALT':
                write_json(self.receipts / 'bulk-opencode.json', self.bulk)
                raise ProofHalt(f'{key}: import names missing field {entry["missing_field"]}; ask what a restore would lose')
            if (index + 1) % 100 == 0:
                print(f'bulk {index + 1}/{len(order)}: {counts}', flush=True)
        after = {p: listing(p) for p in sorted(directories)}
        self.bulk.update(ended_at=time.time(), location_listing_after=after,
            checks=[check('bulk-O9', before, after)], ceiling_hit=any(r.get('http_status') == 413 for r in outcomes))
        self.bulk['request_size_conclusion'] = ('no request ceiling hit; the real server accepted this corpus through the largest recorded POST body'
            if not self.bulk['ceiling_hit'] else 'request-size ceiling was hit; refusals are retained per original')
        write_json(self.receipts / 'bulk-opencode.json', self.bulk)

    def run(self):
        self.setup_imports()
        self.preflight()
        self.live_before = self.live_snapshot()
        self.start_server()
        self.start_host()
        rebuilt = self.cli(['rebuild', '--from-exports', str(LIBRARY), '--to', str(self.archive_path)], 'rebuild')
        assert rebuilt['exit'] == 0
        if not self.args.claude_only:
            self.prove_opencode()
        self.prove_claude()
        self.two_terminal_runs()
        if not self.args.claude_only:
            self.bulk_import()

    def finish(self, error=None):
        teardown_errors = []
        for process in reversed(getattr(self, 'processes', [])):
            try:
                self.stop(process)
            except Exception as failure:
                teardown_errors.append(str(failure))
        invariants = []
        if self.live_before is not None:
            try:
                self.live_after = self.live_snapshot()
                invariants.extend(check(name, self.live_before[name], self.live_after[name]) for name in ('L1', 'L2', 'L3'))
            except Exception as failure:
                teardown_errors.append('live post-read: ' + str(failure))
        originals_unchanged = []
        for row in self.census['originals']:
            try:
                actual = digest(row['path'])
            except OSError as failure:
                actual = type(failure).__name__ + ': ' + str(failure)
            if actual != row['sha256']:
                originals_unchanged.append({'path': row['path'], 'expected': row['sha256'], 'actual': actual})
        invariants.append(check('P5:all-library-originals-unchanged', [], originals_unchanged))
        image_after = {str(p): digest(p) for p in LIBRARY.glob('session-history-*.jsonl.gz')}
        invariants.append(check('P5:library-images-unchanged', self.image_hashes, image_after))
        for key, original in self.copies.items():
            for label, path in (('library_sha256_after', 'library_path'), ('scratch_sha256_after', 'scratch_path')):
                try:
                    original[label] = digest(original[path])
                except OSError as failure:
                    original[label] = type(failure).__name__ + ': ' + str(failure)
            invariants.append(check('P5:copy:' + key, [original['sha256'], original['sha256']],
                [original['library_sha256_after'], original['scratch_sha256_after']]))
        credentials = []
        for folder, directories, files in os.walk(self.root):
            for name in files:
                if name in ('.credentials.json', '.claude.json', 'auth.json'):
                    credentials.append(str(Path(folder) / name))
            for name in directories:
                if name.startswith('.claude-'):
                    credentials.append(str(Path(folder) / name))
        invariants.append(check('P6:no-credential-file', [], credentials))
        sqlite_paths = [str(p) for p in self.root.rglob('*') if p.is_file() and p.suffix in ('.db', '.sqlite3', '.sqlite')]
        invariants.append(check('P1:sqlite-under-scratch', True,
            all(Path(p).resolve().is_relative_to(self.root.resolve()) for p in sqlite_paths)))
        common = {'commit': self.commit, 'tree': self.tree, 'git_status': self.status,
            'started_at': self.started, 'ended_at': time.time(), 'scratch_root': str(self.root),
            'resolved_settings': getattr(self, 'paths', {}), 'sqlite_paths': sqlite_paths,
            'environment': {k: v for k, v in self.env.items() if k not in ('OPENCODE_PASSWORD', 'WORKFLOWY_BROKER_TOKEN')},
            'opencode': {'port': self.port, 'base': self.base, 'info': getattr(self, 'server_info', None),
                         'pid': getattr(getattr(self, 'server', None), 'pid', None)},
            'host_starts': self.host_starts, 'inotify': getattr(self, 'inotify', None),
            'live_before': self.live_before, 'live_after': self.live_after, 'invariants': invariants,
            'two_terminals': getattr(self, 'two_terminals', {}), 'census': str(Path(self.args.census).resolve()),
            'census_commit': self.census['commit'], 'census_tree': self.census['tree'], 'error': error,
            'teardown_errors': teardown_errors}
        for key, document in self.documents.items():
            for item in document['checks']:
                if not item['ok']:
                    self.findings.append({'key': key, 'classification': 'U7-blocking required proof check', 'check': item['name']})
        for key, evidence in getattr(self, 'two_terminals', {}).items():
            self.findings.extend({'key': key, 'classification': 'U7-blocking two-terminal check', 'check': item['name']}
                for item in evidence['checks'] if not item['ok'])
        for start in self.host_starts:
            for recovery in start['recoveries']:
                if recovery.get('status') == 'scheduled':
                    self.findings.append({'key': self.cc_key, 'classification': 'scratch-host finding; never resolved', 'recovery': recovery})
        if hasattr(self, 'bulk'):
            self.findings.extend({'key': row['key'], 'classification': row['classification'], 'outcome': row['outcome']}
                for row in self.bulk.get('non_ok', []))
            self.findings.extend({'classification': 'bulk location-directory change', 'check': item['name']}
                for item in self.bulk.get('checks', []) if not item['ok'])
        for item in invariants:
            if not item['ok']:
                self.findings.append({'classification': 'proof isolation/integrity failure', 'check': item['name']})
        # Cleanup is part of the receipt, not an unrecorded shell follow-up.
        assert self.root.parent == Path('/tmp/opencode') and self.root.name.startswith('u6-proof.')
        shutil.rmtree(self.root)
        common['scratch_deleted'] = not self.root.exists()
        common['findings'] = self.findings
        paths = []
        for key, document in self.documents.items():
            path = self.receipts / (key.replace(':', '-') + '.json')
            write_json(path, {**common, **document})
            paths.append(str(path))
        summary = {**common, 'conversation_receipts': paths, 'checks': {
            key: {'total': len(doc['checks']), 'failed': [c['name'] for c in doc['checks'] if not c['ok']]}
            for key, doc in self.documents.items()}, 'bulk_counts': getattr(self, 'bulk', {}).get('counts', {}),
            'bulk_non_ok': len(getattr(self, 'bulk', {}).get('non_ok', [])),
            'author_note_11': {'atomic_per_session': getattr(self, 'atomic_control', None),
                'location_without_location_get': getattr(self, 'o9', None),
                'minimal_config_route': bool(getattr(self, 'server_info', None) and self.documents),
                'request_size': getattr(self, 'bulk', {}).get('largest_request'), 'O9': getattr(self, 'o9', None)}}
        write_json(self.receipts / 'proof-summary.json', summary)
        if hasattr(self, 'bulk'):
            # Keep the bulk receipt's own run identity and final isolation evidence too.
            self.bulk.update(invariants=invariants, scratch_deleted=common['scratch_deleted'],
                             live_before=self.live_before, live_after=self.live_after)
            write_json(self.receipts / 'bulk-opencode.json', self.bulk)
        print(canonical({'commit': self.commit, 'tree': self.tree, 'checks': summary['checks'],
            'bulk_counts': summary['bulk_counts'], 'findings': len(self.findings), 'error': error,
            'scratch_deleted': common['scratch_deleted'], 'summary': str(self.receipts / 'proof-summary.json')}), flush=True)
        return int(bool(error or self.findings or teardown_errors))


# @beacon[
#   id=opc-history-proof@main,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=One clean-commit real-original proof: isolated OpenCode and host, rebuilt scratch History, independent O1-O9/C1-C9 checks and live read-only L1-L3, then authorized parent-first bulk import (--claude-only proves the Claude path alone; a Claude original without its run folder has its own C3/C8 expectations); records hashes/processes/settings, never copies credentials and deletes scratch while retaining receipts.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--census', required=True, help='completed read-only census.json; reused while the original reader is unchanged')
    parser.add_argument('--receipts', default=str(RECEIPTS / ('u6-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S'))))
    parser.add_argument('--opencode-key', default='opencode:ses_f0218c205ffejgwiPsKMzoNZfa')
    parser.add_argument('--claude-key')
    parser.add_argument('--claude-only', action='store_true',
                        help='prove the Claude path alone: no OpenCode round trip, OpenCode two-terminal run or bulk import')
    args = parser.parse_args(argv)
    proof = Proof.__new__(Proof)
    error = None
    try:
        proof.__init__(args)
        proof.run()
    except BaseException as failure:
        error = {'type': type(failure).__name__, 'reason': str(failure), 'halt': isinstance(failure, ProofHalt)}
        if hasattr(proof, 'receipts'):
            write_json(proof.receipts / 'proof-error.json', {**error, 'traceback': traceback.format_exc()})
        if not hasattr(proof, 'root'):
            print(canonical(error), file=sys.stderr)
            return 1
    return proof.finish(error)


if __name__ == '__main__':
    raise SystemExit(main())
