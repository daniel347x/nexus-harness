"""Retained original-decoding and non-overwriting restoration primitives."""
import hashlib
import io
import json
from pathlib import Path
import tarfile

import pytest

import history_trim as trim
import oc_client
import oc_history as history

NATIVE = '11111111-2222-4333-8444-555555555555'
SID = 'ses_restore12345678'


def original_file(tmp_path, backend='opencode', *, version=1, mutate=None):
    ident = {'opencode': SID, 'claude': 'cc-' + NATIVE,
             'antigravity': 'agy-' + NATIVE, 'antigravity-native': NATIVE}[backend]
    key = backend + ':' + ident
    if backend == 'opencode':
        files = {'session.json': json.dumps({'id': SID, 'location': {'directory': '/display only'}}).encode(),
                 'messages.json': json.dumps([{'id': 'native-msg', 'type': 'user', 'text': 'Original text'}]).encode()}
    elif backend == 'claude':
        files = {'host-record.json': json.dumps({
            'native_uuid': NATIVE, 'execution_id': ident, 'generation': 1, 'cwd': '/display only'}).encode(),
            'projects/project/' + NATIVE + '.jsonl': b'{"type":"user"}\n'}
    elif backend == 'antigravity-native':
        files = {'native-index.json': b'{}', 'native/brain/' + NATIVE + '/transcript.json': b'{}'}
    else:
        record = {'execution_id': ident, 'host_uuid': NATIVE, 'native_session_id': NATIVE}
        if version == 2:
            files = {'agy-meta.json': json.dumps(record).encode()}
        else:
            files = {'agy-records.json': json.dumps([
                {'kind': 'execution', 'record_key': '', 'body': record}]).encode(),
                'agy-events.json': b'[]'}
        files['native/brain/' + NATIVE + '/transcript.json'] = b'old native bytes'
    manifest = {'format': 'session-history-original', 'format_version': version,
                'backend': backend, 'id': ident, 'key': key,
                'witnesses': {key: {'kind': 'claude-transcript', 'ino': 1,
                                    'size': 16, 'mtime_ns': 1, 'last_uuid': None}}}
    if mutate is not None:
        mutate(manifest, files)
    manifest['files'] = [{'name': name, 'bytes': len(data),
                         'sha256': hashlib.sha256(data).hexdigest()} for name, data in files.items()]
    path = tmp_path / (key.replace(':', '-') + '.tar.gz')
    with tarfile.open(path, 'w:gz') as archive:
        for name, data in [('manifest.json', json.dumps(manifest).encode()), *files.items()]:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return path


def rewrite_tar(path, change):
    with tarfile.open(path, 'r:gz') as archive:
        members = [(member, archive.extractfile(member).read()) for member in archive]
    change(members)
    with tarfile.open(path, 'w:gz') as archive:
        for member, data in members:
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))


@pytest.mark.parametrize('backend,version', [('claude', 1), ('opencode', 1),
    ('antigravity', 1), ('antigravity', 2), ('antigravity-native', 1)])
def test_read_original_keeps_supported_offline_formats(tmp_path, backend, version):
    path = original_file(tmp_path, backend, version=version)
    before = path.read_bytes()
    result = history.read_original(path)
    assert result['manifest']['backend'] == backend
    assert path.read_bytes() == before
    assert set(result['members']) == {'manifest.json'} | {
        item['name'] for item in result['manifest']['files']}


@pytest.mark.parametrize('fault', ['hash', 'size', 'extra', 'duplicate', 'directory', 'traversal', 'absolute'])
def test_read_original_rejects_damaged_members_before_writing(tmp_path, fault):
    path = original_file(tmp_path)

    def corrupt(items):
        if fault in ('hash', 'size'):
            member, data = items[1]
            items[1] = member, b'X' * len(data) if fault == 'hash' else data + b'X'
        elif fault == 'duplicate':
            items.append(items[1])
        elif fault == 'directory':
            items[1][0].type = tarfile.DIRTYPE
        else:
            items.append((tarfile.TarInfo({'extra': 'extra', 'traversal': '../escape',
                                          'absolute': '/escape'}[fault]), b'X'))

    rewrite_tar(path, corrupt)
    with pytest.raises(history.OriginalUnusable):
        history.read_original(path)
    assert sorted(item.name for item in tmp_path.iterdir()) == [path.name]


def test_read_original_neon_version_two_is_not_an_opencode_format(tmp_path):
    path = original_file(tmp_path, 'opencode', version=2)
    with pytest.raises(history.OriginalUnusable, match='unsupported original version'):
        history.read_original(path)


def test_restore_file_comparison_keeps_transcript_growth_and_rejects_other_changes(tmp_path):
    path = tmp_path / 'transcript.jsonl'
    assert trim._restore_file_matches(path, b'original\n', True) == 'absent'
    path.write_bytes(b'original\nappended\n')
    assert trim._restore_file_matches(path, b'original\n', True) == 'equal'
    assert trim._restore_file_matches(path, b'original\n', False) == 'conflict'
    path.write_bytes(b'altered\n')
    assert trim._restore_file_matches(path, b'original\n', True) == 'conflict'
    path.unlink()
    path.mkdir()
    assert trim._restore_file_matches(path, b'original\n', True) == 'conflict'


def test_restore_links_never_replace_a_target_and_remove_their_own_temporary_file(tmp_path):
    path = tmp_path / 'native/data'
    assert trim._restore_link_file(path, b'original', 1000, False) == 'written'
    assert trim._restore_link_file(path, b'original', 1000, False) == 'equal'
    assert trim._restore_link_file(path, b'different', 1000, False) == 'conflict'
    assert path.read_bytes() == b'original'
    assert sorted(item.name for item in path.parent.iterdir()) == ['data']


def test_oc_import_session_uses_the_native_transfer_shape(monkeypatch):
    calls = []
    monkeypatch.setattr(oc_client, 'oc_request', lambda *args: calls.append(args) or (200, {}))
    info, messages = {'id': SID}, [{'id': 'message', 'type': 'user'}]
    assert oc_client.oc_import_session(info, messages, '/native directory') == (200, {})
    assert calls == [('POST', '/api/experimental/session/import', {
        'info': info, 'messages': messages, 'location': {'directory': '/native directory'}})]


def test_read_original_accepts_unrecorded_null_claude_cwd(tmp_path):
    def set_null_cwd(_manifest, files):
        rec = json.loads(files['host-record.json'].decode('utf-8'))
        rec['cwd'] = None
        files['host-record.json'] = json.dumps(rec).encode('utf-8')

    path = original_file(tmp_path, 'claude', mutate=set_null_cwd)
    parsed = history.read_original(path)
    assert parsed['record']['cwd'] is None


def test_restore_claude_original_with_runtime_channels_and_empty_stdout_revives_no_fifo(tmp_path):
    """P6: files-only no-replace restore writes remaining regular bytes (incl. 0-byte stdout) and revives zero FIFOs."""
    state_root = tmp_path / 'host-state'
    projects_root = tmp_path / 'projects'
    state_root.mkdir()
    projects_root.mkdir()

    def build_with_fifo(manifest, files):
        files[f'run/{NATIVE}/prompt.md'] = b'Birth prompt restored\n'
        files[f'run/{NATIVE}/g000001/stdout.bin'] = b''
        files[f'run/{NATIVE}/g000001/stderr.bin'] = b'err-line\n'
        manifest['runtime_channels'] = [
            {
                'name': f'run/{NATIVE}/g000001/stdin.fifo',
                'path': str(state_root / NATIVE / 'g000001' / 'stdin.fifo'),
                'kind': 'fifo',
                'dev': 2049,
                'ino': 44444,
            }
        ]

    archive_dir = tmp_path / 'archives'
    archive_dir.mkdir()
    path = original_file(archive_dir, 'claude', mutate=build_with_fifo)
    parsed = history.read_original(path)
    assert len(parsed['runtime_channels']) == 1

    class _Sources:
        projects = projects_root

    class _Host:
        def call(self, method, **_kw):
            assert method == 'health'
            return {'state_root': str(state_root)}

    item = {}
    witnesses = trim._restore_claude_original(parsed, _Sources(), _Host(), item)
    assert item['outcome'] == 'restored'
    assert witnesses == [f'claude:cc-{NATIVE}']
    assert (projects_root / 'project' / f'{NATIVE}.jsonl').read_bytes() == b'{"type":"user"}\n'
    assert (state_root / NATIVE / 'prompt.md').read_bytes() == b'Birth prompt restored\n'
    assert (state_root / NATIVE / 'g000001' / 'stdout.bin').read_bytes() == b''
    assert (state_root / NATIVE / 'g000001' / 'stderr.bin').read_bytes() == b'err-line\n'
    # FIFO is NEVER recreated or revived!
    assert not (state_root / NATIVE / 'g000001' / 'stdin.fifo').exists()

    # Conflict refusal on differing existing regular target stays intact.
    (state_root / NATIVE / 'g000001' / 'stdout.bin').write_bytes(b'altered')
    conflict_item = {}
    assert trim._restore_claude_original(parsed, _Sources(), _Host(), conflict_item) == []
    assert conflict_item['outcome'] == 'conflict'
    assert (state_root / NATIVE / 'g000001' / 'stdout.bin').read_bytes() == b'altered'

