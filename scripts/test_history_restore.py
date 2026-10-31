"""Restore contract: synthetic originals and endpoints only, never a live store."""
import copy
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile

# oc_client reads its endpoint/password on import, before pytest fixtures run.
os.environ['OPENCODE_BASE'] = 'http://127.0.0.1:1'
os.environ['OPENCODE_PASSWORD'] = 'restore-test-only'

import pytest
import oc_history as h
from test_oc_history import (isolated_settings, archive_env, trim_env, archive_and_export,
    fake_oc_delete, jsonl, record, CC, OC, UUID, SID, MS, oc_info, oc_error)


@pytest.fixture(autouse=True)
def no_native_endpoints(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('test must supply a fake OpenCode endpoint')
    monkeypatch.setattr(h.oc_client, 'oc_request', forbidden)
    monkeypatch.setattr(h.oc_client, 'oc_raw', forbidden)


def original_file(tmp_path, backend='opencode', *, mutate=None):
    key = OC if backend == 'opencode' else CC
    info = {**oc_info(), 'location': {'directory': '/synthetic'}}
    messages = [{'id': 'msg-1', 'type': 'user', 'text': 'hello'}]
    rec = {'native_uuid': UUID, 'execution_id': 'cc-' + UUID, 'generation': 1,
           'cwd': '/synthetic', 'run_dir': '/old/' + UUID + '/g000001'}
    files = ({'session.json': json.dumps(info).encode(), 'messages.json': json.dumps(messages).encode()}
        if backend == 'opencode' else {'host-record.json': json.dumps(rec).encode(),
            f'projects/slug/{UUID}.jsonl': b'{"type":"user"}\n', f'run/{UUID}/g000001/prompt.md': b'prompt'})
    manifest = {'format': 'session-history-original', 'format_version': 1, 'key': key,
                'backend': backend, 'id': key.split(':')[1], 'witnesses': {
                    key: {'kind': 'claude-transcript', 'mtime_ns': MS * 1000000 + 123}}}
    if mutate:
        mutate(manifest, files)
    manifest['files'] = [{'name': n, 'bytes': len(d), 'sha256': hashlib.sha256(d).hexdigest()} for n, d in files.items()]
    path = tmp_path / (key.replace(':', '-') + '.tar.gz')
    h._publish_original(path, [('manifest.json', json.dumps(manifest).encode(), 1)] + [(n, d, 1) for n, d in files.items()])
    return path


def rewrite_tar(path, change):
    with tarfile.open(path, 'r:gz') as source:
        items = [(m, source.extractfile(m).read()) for m in source]
    change(items)
    with tarfile.open(path, 'w:gz') as target:
        for member, data in items:
            member.size = len(data)
            target.addfile(member, io.BytesIO(data))


@pytest.mark.parametrize('fault', ['hash', 'size', 'extra', 'absent', 'duplicate', 'directory', 'traversal', 'absolute', 'version', 'identity'])
def test_read_original_damaged(tmp_path, fault):
    path = original_file(tmp_path)

    def change(items):
        if fault == 'hash':
            items[1] = (items[1][0], b'X' * len(items[1][1]))
        elif fault == 'size':
            items[1] = (items[1][0], items[1][1] + b' ')
        elif fault in ('extra', 'traversal', 'absolute'):
            name = {'extra': 'extra', 'traversal': '../x', 'absolute': '/x'}[fault]
            items.append((tarfile.TarInfo(name), b'x'))
        elif fault == 'absent':
            items.pop()
        elif fault == 'duplicate':
            items.append(items[1])
        elif fault == 'directory':
            items[1][0].type = tarfile.DIRTYPE
        else:
            manifest = json.loads(items[0][1])
            manifest['format_version' if fault == 'version' else 'id'] = 2 if fault == 'version' else 'ses_other'
            items[0] = (items[0][0], json.dumps(manifest).encode())
    rewrite_tar(path, change)
    with pytest.raises(h.OriginalUnusable) as error:
        h.read_original(path)
    assert error.value.kind == 'damaged'


@pytest.mark.parametrize('field', ['session.id', 'location.directory', 'messages.list', 'message.id', 'message.type',
    'native_uuid', 'execution_id', 'generation', 'cwd', 'main-transcript', 'agent-transcript', 'prompt'])
def test_read_original_missing_material(tmp_path, field):
    backend = 'opencode' if field in ('session.id', 'location.directory', 'messages.list', 'message.id', 'message.type') else 'claude'

    def change(manifest, files):
        if field == 'main-transcript':
            files.pop(f'projects/slug/{UUID}.jsonl')
        elif field == 'agent-transcript':
            manifest['witnesses'][CC + '/agent-x'] = {'kind': 'claude-transcript', 'mtime_ns': 1}
        elif field == 'prompt':
            files.pop(f'run/{UUID}/g000001/prompt.md')
        elif field in ('native_uuid', 'execution_id', 'generation', 'cwd'):
            value = json.loads(files['host-record.json'])
            value.pop(field)
            files['host-record.json'] = json.dumps(value).encode()
        elif field in ('session.id', 'location.directory'):
            value = json.loads(files['session.json'])
            (value if field == 'session.id' else value['location']).pop('id' if field == 'session.id' else 'directory')
            files['session.json'] = json.dumps(value).encode()
        else:
            value = json.loads(files['messages.json'])
            if field == 'messages.list':
                value = {}
            else:
                value[0].pop(field.split('.')[1])
            files['messages.json'] = json.dumps(value).encode()
    path = original_file(tmp_path, backend, mutate=change)
    with pytest.raises(h.OriginalUnusable) as error:
        h.read_original(path)
    assert error.value.kind == 'missing'


@pytest.mark.parametrize('backend', ['opencode', 'claude'])
def test_read_original_accepts_prune_written_and_restore_finds_path(trim_env, monkeypatch, backend):
    e = trim_env
    e.sources.infos[0]['location'] = {'directory': '/synthetic'}
    e.sources.records[0]['cwd'] = '/synthetic'
    e.host.implemented = ['forget']
    agent = e.path.with_suffix('') / 'subagents/agent-child.jsonl'
    jsonl(agent, [record('user', 'child')])
    run = e.tmp / 'state' / UUID / 'g000001'
    run.mkdir(parents=True)
    (run / 'prompt.md').write_text('fixture')
    e.sources.records[0]['run_dir'] = str(run)
    e.sources._transcripts = None
    archive_and_export(e)
    fake_oc_delete(e, monkeypatch)
    assert not e.run()['failures']
    key = OC if backend == 'opencode' else CC
    settings = h.oc_history_settings.load()
    path = Path(settings.originals_dir) / '2026-10' / (key.replace(':', '-') + '.tar.gz')
    before = path.read_bytes()
    assert h.read_original(path)['manifest']['key'] == key
    result = h.restore(e.con, settings, key, sources=e.sources, host=e.host)
    assert result['conversations'][0]['original'] == str(path)
    assert path.read_bytes() == before


def test_mark_restored_advances_clock_and_republishes_only_selected_keys(trim_env, monkeypatch):
    e = trim_env
    h._mark_pruned(e.con, [OC, CC])
    h.export_archive(e.con)
    before = {r['key']: dict(r) for r in e.con.execute('SELECT * FROM sessions')}
    clock = max(r['pruned_at'] for r in before.values())
    monkeypatch.setattr(h, 'now_ms', lambda: 1)
    assert h._mark_restored(e.con, [OC, 'absent']) == [OC]
    after = {r['key']: dict(r) for r in e.con.execute('SELECT * FROM sessions')}
    assert after[CC] == before[CC]
    assert after[OC] == {**before[OC], 'pruned_at': None, 'archived_at': clock + 1}
    assert h.export_archive(e.con)['exported']
    with gzip.open(h.export_path(h.oc_history_settings.load(), MS), 'rt') as f:
        lines = [json.loads(line) for line in f]
    assert lines[0]['through'] >= clock + 1
    assert next(r for r in lines if r.get('key') == OC)['pruned_at'] is None
    changes = e.con.total_changes
    assert h._mark_restored(e.con, [OC]) == [] and e.con.total_changes == changes
    assert not h.export_archive(e.con)['exported']


@pytest.mark.parametrize('key,expected', [(SID, OC), (OC, OC), ('cc-' + UUID, CC), (CC + '/agent-x', CC)])
def test_restore_cli_key_normalization(key, expected):
    assert h.parser().parse_args(['restore', key]).key == expected


def test_restore_cli_seed_output_exit_and_log(tmp_path, monkeypatch, capsys):
    settings = h.oc_history_settings.load()
    seen = []
    real_seed = h.seed_missing
    monkeypatch.setattr(h, 'seed_missing', lambda s: (seen.append(s), real_seed(s))[1])
    assert h.main(['restore', OC]) == 1
    assert seen == [settings]
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith('failed ' + OC)
    assert json.loads(lines[1])['conversations'][0]['detail'] == 'History has no row for ' + OC
    assert (Path(settings.archive_path).parent / 'history.log').read_text().count('history: restore ') == 1
    with pytest.raises(SystemExit) as error:
        h.parser().parse_args(['restore', OC, '--force'])
    assert error.value.code == 2
