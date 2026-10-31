"""Restore contract: synthetic originals and endpoints only, never a live store."""
import copy
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import time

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
    monkeypatch.setattr(h.oc_client, 'oc_request', lambda *args, **kwargs: (503, 'path-rule test only'))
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


CHILD = 'ses_restorechild'
CHILD_KEY = 'opencode:' + CHILD


@pytest.fixture
def trimmed(trim_env, monkeypatch):
    """Real archive/prune originals, including a native child and a Claude subagent."""
    e = trim_env
    e.settings = h.oc_history_settings.load()
    e.sources.infos[0]['location'] = {'directory': '/synthetic'}
    e.sources.infos[0]['time']['updated'] += 10
    e.sources.messages[SID][-1]['time']['completed'] = MS + 1001
    child = {**oc_info(CHILD), 'parentID': SID, 'location': {'directory': '/synthetic'}}
    e.sources.infos.append(child)
    e.sources.messages[CHILD] = [{'id': 'child-user', 'type': 'user', 'text': 'child', 'time': {'created': MS}}]
    e.sources.records[0].update(cwd='/synthetic')
    run = e.tmp / 'state' / UUID / 'g000001'
    run.mkdir(parents=True)
    (run / 'prompt.md').write_text('fixture prompt')
    (run / 'stdout.bin').write_bytes(b'restored stdout\n')
    (run / 'stdin.bin').write_bytes(b'restored stdin\n')
    e.sources.records[0]['run_dir'] = str(run)
    agent = e.path.with_suffix('') / 'subagents/agent-child.jsonl'
    jsonl(agent, [record('user', 'child')])
    agent.with_suffix('.meta.json').write_text('{"agentType":"fixture"}')
    precise = time.time_ns() + 1000000000
    os.utime(e.path, ns=(precise, precise))
    e.sources._transcripts = None
    archive_and_export(e)
    e.before_rows = {r['key']: dict(r) for r in e.con.execute('SELECT * FROM sessions')}
    e.host.implemented = ['forget']
    fake_oc_delete(e, monkeypatch)
    assert set(e.run()['deleted']) == {OC, CHILD_KEY, CC, CC + '/agent-child'}
    return e


def fake_import(e, monkeypatch, *, conflict_race=False, info_changes=None, message_changes=None, status=200):
    calls = []

    def request(method, path, body=None, *args, **kwargs):
        assert method == 'POST' and path == '/api/experimental/session/import'
        calls.append(copy.deepcopy(body))
        assert body['location'] == body['info']['location']
        if status not in (200, 409):
            return status, {'message': 'synthetic import refusal'}
        info = copy.deepcopy(body['info'])
        if info.get('parentID'):
            assert any(i['id'] == info['parentID'] for i in e.sources.infos), 'parent must already exist'
        info.setdefault('time', {})['updated'] = MS + 99999
        info['slug'] = 'imported-slug'
        if info_changes:
            info_changes(info)
        messages = copy.deepcopy([m for m in body['messages'] if h._original_message_settled(m)])
        if message_changes:
            message_changes(messages)
        e.sources.infos.append(info)
        e.sources.messages[info['id']] = messages
        return (409 if conflict_race else 200), info
    monkeypatch.setattr(h.oc_client, 'oc_request', request)
    return calls


@pytest.mark.parametrize('key', [OC, CHILD_KEY, SID])
def test_restore_opencode_parent_first_for_child_and_parent_keys(trimmed, monkeypatch, key):
    e = trimmed
    calls = fake_import(e, monkeypatch)
    result = h.restore(e.con, e.settings, key, sources=e.sources, host=e.host)
    assert [b['info']['id'] for b in calls] == [SID, CHILD]
    assert [r['key'] for r in result['conversations']] == [OC, CHILD_KEY]
    assert all(r['outcome'] == 'restored' for r in result['conversations'])
    assert result['history_cleared'] == [OC, CHILD_KEY]
    assert all(r['differences'] for r in result['conversations'])  # imported clocks/slug are disclosed
    for before in e.before_rows.values():
        if before['backend'] == 'claude':
            assert e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (before['key'],)).fetchone()[0] is not None


def test_restore_opencode_409_verifies_then_rerun_is_noop(trimmed, monkeypatch):
    e = trimmed
    calls = fake_import(e, monkeypatch, conflict_race=True)
    first = h.restore(e.con, e.settings, OC, sources=e.sources, host=e.host)
    assert first['history_cleared'] == [OC, CHILD_KEY]
    before = restore_snapshot(e)
    again = h.restore(e.con, e.settings, OC, sources=e.sources, host=e.host)
    assert len(calls) == 2 and all(r['outcome'] == 'already-restored' for r in again['conversations'])
    assert again['history_cleared'] == [] and again['exports']['exported'] == []
    assert restore_snapshot(e) == before


def restore_snapshot(e):
    files = {str(p): (p.stat().st_ino, p.stat().st_size, p.stat().st_mtime_ns) for folder in (
        Path(e.settings.export_dir), e.sources.projects, e.tmp / 'state') for p in folder.rglob('*') if p.is_file()}
    return {'rows': [dict(r) for r in e.con.execute('SELECT * FROM sessions ORDER BY key')],
            'files': files, 'infos': copy.deepcopy(e.sources.infos),
            'messages': copy.deepcopy(e.sources.messages)}


@pytest.mark.parametrize('change', ['parent', 'message-id', 'content-id', 'reasoning', 'tool-output', 'message-field'])
def test_restore_opencode_existing_conflict_does_not_import_or_clear(trimmed, monkeypatch, change):
    e = trimmed
    path = Path(e.settings.originals_dir) / '2026-10' / (OC.replace(':', '-') + '.tar.gz')
    original = h.read_original(path)
    info, messages = copy.deepcopy(original['info']), copy.deepcopy(original['messages'])
    if change == 'parent':
        info['parentID'] = 'ses_other'
    elif change == 'message-id':
        messages[0]['id'] = 'different'
    else:
        messages[-1]['content'] = [{'type': 'tool', 'id': 'changed', 'state': {'output': 'changed'}, 'reasoning': 'changed'}]
        if change == 'message-field':
            messages[-1].pop('model')
    e.sources.infos = [info]
    e.sources.messages[SID] = messages
    before = restore_snapshot(e)
    result = h.restore(e.con, e.settings, OC, sources=e.sources, host=e.host)
    assert [r['outcome'] for r in result['conversations']] == ['conflict']
    assert result['history_cleared'] == [] and restore_snapshot(e) == before


def test_restore_opencode_unsettled_and_live_only_fields_are_disclosed(trimmed, monkeypatch):
    e = trimmed
    path = Path(e.settings.originals_dir) / '2026-10' / (OC.replace(':', '-') + '.tar.gz')
    original = h.read_original(path)
    messages = original['messages'] + [{'id': 'unsettled', 'type': 'assistant', 'time': {'created': MS}}]
    manifest = original['manifest']
    files = dict(original['members'])
    files['messages.json'] = json.dumps(messages).encode()
    manifest['files'] = [{'name': n, 'bytes': len(d), 'sha256': hashlib.sha256(d).hexdigest()}
                         for n, d in files.items() if n != 'manifest.json']
    files['manifest.json'] = json.dumps(manifest).encode()
    h._publish_original(path, [(n, d, 1) for n, d in files.items()])
    fake_import(e, monkeypatch, message_changes=lambda rows: rows[0].update(imported_extra='extra'))
    result = h.restore(e.con, e.settings, OC, sources=e.sources, host=e.host)
    item = result['conversations'][0]
    assert item['outcome'] == 'restored' and item['not_imported'] == ['unsettled']
    assert any(d['path'] == '$.messages[0].imported_extra' and d['kind'] == 'live-only' for d in item['differences'])


def test_restore_opencode_http_failure_stops_tree(trimmed, monkeypatch):
    e = trimmed
    calls = fake_import(e, monkeypatch, status=422)
    result = h.restore(e.con, e.settings, OC, sources=e.sources, host=e.host)
    assert len(calls) == 1 and [r['outcome'] for r in result['conversations']] == ['failed']
    assert result['conversations'][0]['import_error'] == {'status': 422, 'body': {'message': 'synthetic import refusal'}}
    assert result['history_cleared'] == []


class RestoreInterrupted(BaseException):
    pass


@pytest.mark.parametrize('point', ['first-import', 'all-imports', 'mark-restored'])
def test_restore_opencode_kill_points_complete_on_rerun(trimmed, monkeypatch, point):
    e = trimmed
    fake_import(e, monkeypatch)
    if point == 'first-import':
        real = h.oc_client.oc_import_session

        def interrupted(*args):
            real(*args)
            raise RestoreInterrupted()
        monkeypatch.setattr(h.oc_client, 'oc_import_session', interrupted)
    elif point == 'all-imports':
        real = h._mark_restored

        def interrupted(*args):
            raise RestoreInterrupted()
        monkeypatch.setattr(h, '_mark_restored', interrupted)
    else:
        real = h.export_archive

        def interrupted(*args):
            raise RestoreInterrupted()
        monkeypatch.setattr(h, 'export_archive', interrupted)
    with pytest.raises(RestoreInterrupted):
        h.restore(e.con, e.settings, OC, sources=e.sources, host=e.host)
    if point == 'first-import':
        monkeypatch.setattr(h.oc_client, 'oc_import_session', real)
    else:
        monkeypatch.setattr(h, '_mark_restored' if point == 'all-imports' else 'export_archive', real)
    result = h.restore(e.con, e.settings, OC, sources=e.sources, host=e.host)
    assert all(r['outcome'] in ('restored', 'already-restored') for r in result['conversations'])
    assert all(r['pruned_at'] is None for r in e.con.execute("SELECT pruned_at FROM sessions WHERE backend='opencode'"))
    assert h.export_archive(e.con)['exported'] == []
    assert all(r['outcome'] == 'already-restored' for r in h.restore(
        e.con, e.settings, OC, sources=e.sources, host=e.host)['conversations'])


def test_oc_import_session_wire_shape(monkeypatch):
    calls = []
    monkeypatch.setattr(h.oc_client, 'oc_request', lambda *args: (calls.append(args), (409, {'message': 'exists'}))[1])
    assert h.oc_client.oc_import_session({'id': SID}, [{'id': 'msg-1'}], '/synthetic') == (409, {'message': 'exists'})
    assert calls == [('POST', '/api/experimental/session/import', {
        'info': {'id': SID}, 'messages': [{'id': 'msg-1'}], 'location': {'directory': '/synthetic'}})]
