"""Restore contract: synthetic originals and endpoints only, never a live store."""
import copy
import asyncio
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import time
import shutil
import threading

# oc_client reads its endpoint/password on import, before pytest fixtures run.
os.environ['OPENCODE_BASE'] = 'http://127.0.0.1:1'
os.environ['OPENCODE_PASSWORD'] = 'restore-test-only'

import pytest
import history_trim as t
import oc_history as h
from test_oc_history import (isolated_settings, archive_env, trim_env, archive_and_export,
    fake_oc_delete, jsonl, record, CC, OC, UUID, SID, MS, oc_info, oc_error)
from test_claude_forget import offline_host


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
    t._publish_original(path, [('manifest.json', json.dumps(manifest).encode(), 1)] + [(n, d, 1) for n, d in files.items()])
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
        elif field == 'prompt':   # the run folder is there, its prompt is not
            files.pop(f'run/{UUID}/g000001/prompt.md')
            files[f'run/{UUID}/g000001/launch.json'] = b'{}'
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


def test_read_original_accepts_a_claude_original_whose_run_folder_was_gone_before_the_trim(tmp_path):
    """Its host record still names a run_dir, but the folder was lost before the trim: the original holds no run
    member, and only an original that holds its run folder must hold the prompt."""
    path = original_file(tmp_path, 'claude', mutate=lambda manifest, files: files.pop(f'run/{UUID}/g000001/prompt.md'))
    original = h.read_original(path)
    assert original['run_folder'] is False and original['record']['run_dir'].endswith('/g000001')
    assert list(original['transcripts']) == [f'projects/slug/{UUID}.jsonl']
    assert h.read_original(original_file(tmp_path / 'with', 'claude'))['run_folder'] is True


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
    result = t.restore(key, con=e.con, settings=settings, sources=e.sources, host=e.host)
    assert result['conversations'][0]['original'] == str(path)
    assert path.read_bytes() == before


def test_mark_restored_advances_clock_and_republishes_only_selected_keys(trim_env, monkeypatch):
    e = trim_env
    t._mark_pruned(e.con, [OC, CC])
    h.export_archive(e.con)
    before = {r['key']: dict(r) for r in e.con.execute('SELECT * FROM sessions')}
    clock = max(r['pruned_at'] for r in before.values())
    monkeypatch.setattr(h, 'now_ms', lambda: 1)
    assert t._mark_restored(e.con, [OC, 'absent']) == [OC]
    after = {r['key']: dict(r) for r in e.con.execute('SELECT * FROM sessions')}
    assert after[CC] == before[CC]
    assert after[OC] == {**before[OC], 'pruned_at': None, 'restored_at': clock + 1, 'archived_at': clock + 1}
    assert h.export_archive(e.con)['exported']
    with gzip.open(h.export_path(h.oc_history_settings.load(), MS), 'rt') as f:
        lines = [json.loads(line) for line in f]
    assert lines[0]['through'] >= clock + 1
    assert next(r for r in lines if r.get('key') == OC)['pruned_at'] is None
    changes = e.con.total_changes
    assert t._mark_restored(e.con, [OC]) == [] and e.con.total_changes == changes
    assert not h.export_archive(e.con)['exported']


@pytest.mark.parametrize('key', [OC, CC])
def test_hand_restored_fact_survives_backup_rebuild_and_only_holds_automatic(trim_env, key):
    e = trim_env
    t._mark_pruned(e.con, [key])
    assert t._mark_restored(e.con, [key]) == [key]
    restored = e.con.execute('SELECT restored_at FROM sessions WHERE key=?', (key,)).fetchone()[0]
    assert key not in e.plan(automatic=True)['eligible']
    assert key in e.plan()['eligible']
    h.export_archive(e.con)
    settings = h.oc_history_settings.load()
    rebuilt = h.rebuild(settings.export_dir, e.tmp / 'restored-rebuilt.sqlite3')
    with h.open_archive(rebuilt['path']) as con:
        assert con.execute('SELECT restored_at FROM sessions WHERE key=?', (key,)).fetchone()[0] == restored
    t._mark_pruned(e.con, [key])  # Explicit pruning does not erase the durable fact.
    assert e.con.execute('SELECT restored_at FROM sessions WHERE key=?', (key,)).fetchone()[0] == restored


def test_automatic_executor_rechecks_hand_restored_fact(trim_env, monkeypatch):
    e = trim_env
    calls = fake_oc_delete(e, monkeypatch)
    write_plan = t._write_plan

    def restore_after_plan(plan, settings):
        path = write_plan(plan, settings)
        t._mark_restored(e.con, [OC])
        return path

    monkeypatch.setattr(t, '_write_plan', restore_after_plan)
    result = e.run(automatic=True)
    assert calls == [] and OC not in result['deleted']
    assert any('restored by hand' in r['reason'] for r in result['skipped'])


def test_old_schema_migration_and_readonly_plan(trim_env):
    e = trim_env
    e.con.execute('ALTER TABLE sessions DROP COLUMN restored_at')
    assert set(e.plan(automatic=True)['eligible']) == {OC, CC}
    migrated = h.open_archive(h.oc_history_settings.load().archive_path)
    try:
        assert 'restored_at' in {r[1] for r in migrated.execute('PRAGMA table_info(sessions)')}
        assert all(r[0] is None for r in migrated.execute('SELECT restored_at FROM sessions'))
    finally:
        migrated.close()


@pytest.mark.parametrize('backend', ['opencode', 'claude'])
def test_restored_child_keeps_deleting_parent_automatic_only(trim_env, backend):
    e = trim_env
    if backend == 'opencode':
        child = 'ses_restoredChild'
        e.sources.infos.append(oc_info(child, parentID=SID, metadata={}))
        e.sources.messages[child] = []
        parent, key = OC, 'opencode:' + child
    else:
        jsonl(e.path.with_suffix('') / 'subagents/agent-child.jsonl', [record('user', 'child')])
        e.sources._transcripts = None
        parent, key = CC, CC + '/agent-child'
    archive_and_export(e)
    t._mark_restored(e.con, [key])
    assert {key, parent}.isdisjoint(e.plan(automatic=True)['eligible'])
    assert {key, parent} <= set(e.plan()['eligible'])


def test_sweep_keeps_hand_restored_both_backends(trim_env, monkeypatch):
    from dataclasses import replace
    e = trim_env
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    t._mark_restored(e.con, [CC, OC])
    calls = fake_oc_delete(e, monkeypatch)
    result = h.sweep(e.con, replace(h.oc_history_settings.load(), trim_enabled=True),
                     sources=e.sources, telemetry=e.telemetry, workflowy_factory=lambda: e.wf,
                     host=e.host, pins=e.pins)
    assert result['trim']['plan']['eligible'] == [] and calls == []
    assert result['trim']['deleted'] == []


def test_rebuild_legacy_images_without_restored_fact(trim_env):
    e = trim_env
    settings = h.oc_history_settings.load()
    for path in Path(settings.export_dir).glob('*.jsonl.gz'):
        with gzip.open(path, 'rt') as source:
            rows = [json.loads(line) for line in source]
        for row in rows:
            row.pop('restored_at', None)
        with gzip.open(path, 'wt') as target:
            target.writelines(json.dumps(row) + '\n' for row in rows)
    rebuilt = h.rebuild(settings.export_dir, e.tmp / 'legacy-rebuilt.sqlite3')
    con = h.open_archive(rebuilt['path'])
    try:
        assert all(row[0] is None for row in con.execute('SELECT restored_at FROM sessions'))
    finally:
        con.close()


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
    assert (Path(settings.archive_path).parent / 'history-operations.log').read_text().count('history: restore ') == 1
    with pytest.raises(SystemExit) as error:
        h.parser().parse_args(['restore', OC, '--force'])
    assert error.value.code == 2


def test_restore_cli_preparation_failure_is_a_plain_rerunnable_outcome(monkeypatch, capsys):
    def broken(settings):
        raise OSError('scratch image unavailable')
    monkeypatch.setattr(h, 'seed_missing', broken)
    assert h.main(['restore', OC]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith('failed ' + OC) and 'same command again' in lines[0]
    assert json.loads(lines[1])['history_cleared'] == []


CHILD = 'ses_restorechild'
CHILD_KEY = 'opencode:' + CHILD


def _trimmed(e, monkeypatch, *, run_folder=True):
    """Real archive/prune originals, including a native child and a Claude subagent. run_folder=False: the host record
    names its run_dir, but the folder was already gone when the conversation was trimmed."""
    e.settings = h.oc_history_settings.load()
    e.sources.infos[0]['location'] = {'directory': '/synthetic'}
    e.sources.infos[0]['time']['updated'] += 10
    e.sources.messages[SID][-1]['time']['completed'] = MS + 1001
    child = {**oc_info(CHILD), 'parentID': SID, 'location': {'directory': '/synthetic'}}
    e.sources.infos.append(child)
    e.sources.messages[CHILD] = [{'id': 'child-user', 'type': 'user', 'text': 'child', 'time': {'created': MS}}]
    e.sources.records[0].update(cwd='/synthetic')
    run = e.tmp / 'state' / UUID / 'g000001'
    if run_folder:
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


@pytest.fixture
def trimmed(trim_env, monkeypatch):
    return _trimmed(trim_env, monkeypatch)


@pytest.fixture
def trimmed_folderless(trim_env, monkeypatch):
    return _trimmed(trim_env, monkeypatch, run_folder=False)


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
        messages = copy.deepcopy([m for m in body['messages'] if t.OpenCodeTrim._original_message_settled(m)])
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
    result = t.restore(key, con=e.con, settings=e.settings, sources=e.sources, host=e.host)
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
    first = t.restore(OC, con=e.con, settings=e.settings, sources=e.sources, host=e.host)
    assert first['history_cleared'] == [OC, CHILD_KEY]
    before = restore_snapshot(e)
    again = t.restore(OC, con=e.con, settings=e.settings, sources=e.sources, host=e.host)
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
    result = t.restore(OC, con=e.con, settings=e.settings, sources=e.sources, host=e.host)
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
    t._publish_original(path, [(n, d, 1) for n, d in files.items()])
    fake_import(e, monkeypatch, message_changes=lambda rows: rows[0].update(imported_extra='extra'))
    result = t.restore(OC, con=e.con, settings=e.settings, sources=e.sources, host=e.host)
    item = result['conversations'][0]
    assert item['outcome'] == 'restored' and item['not_imported'] == ['unsettled']
    assert any(d['path'] == '$.messages[0].imported_extra' and d['kind'] == 'live-only' for d in item['differences'])


def test_restore_opencode_http_failure_stops_tree(trimmed, monkeypatch):
    e = trimmed
    calls = fake_import(e, monkeypatch, status=422)
    result = t.restore(OC, con=e.con, settings=e.settings, sources=e.sources, host=e.host)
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
        real = t._mark_restored

        def interrupted(*args):
            raise RestoreInterrupted()
        monkeypatch.setattr(t, '_mark_restored', interrupted)
    else:
        real = h.export_archive

        def interrupted(*args):
            raise RestoreInterrupted()
        monkeypatch.setattr(h, 'export_archive', interrupted)
    with pytest.raises(RestoreInterrupted):
        t.restore(OC, con=e.con, settings=e.settings, sources=e.sources, host=e.host)
    if point == 'first-import':
        monkeypatch.setattr(h.oc_client, 'oc_import_session', real)
    else:
        monkeypatch.setattr(t if point == 'all-imports' else h,
                            '_mark_restored' if point == 'all-imports' else 'export_archive', real)
    result = t.restore(OC, con=e.con, settings=e.settings, sources=e.sources, host=e.host)
    assert all(r['outcome'] == 'restored' for r in result['conversations'])
    assert all(r['pruned_at'] is None for r in e.con.execute("SELECT pruned_at FROM sessions WHERE backend='opencode'"))
    assert h.export_archive(e.con)['exported'] == []
    assert all(r['outcome'] == 'already-restored' for r in t.restore(
        OC, con=e.con, settings=e.settings, sources=e.sources, host=e.host)['conversations'])


def test_oc_import_session_wire_shape(monkeypatch):
    calls = []
    monkeypatch.setattr(h.oc_client, 'oc_request', lambda *args: (calls.append(args), (409, {'message': 'exists'}))[1])
    assert h.oc_client.oc_import_session({'id': SID}, [{'id': 'msg-1'}], '/synthetic') == (409, {'message': 'exists'})
    assert calls == [('POST', '/api/experimental/session/import', {
        'info': {'id': SID}, 'messages': [{'id': 'msg-1'}], 'location': {'directory': '/synthetic'}})]


@pytest.fixture
def claude_restore(trimmed):
    yield from _claude_restore(trimmed)


@pytest.fixture
def folderless_restore(trimmed_folderless):
    """The same trimmed Claude conversation, archived after its run folder was already gone."""
    yield from _claude_restore(trimmed_folderless)


def _claude_restore(e):
    # Holding the deleted inode makes the re-capture assertion deterministic even
    # on a filesystem which immediately recycles an unlinked fixture's inode.
    old = e.path.open('rb')
    e.path.unlink()
    shutil.rmtree(e.path.with_suffix(''))
    shutil.rmtree(e.tmp / 'state' / UUID, ignore_errors=True)   # absent for a folderless original
    with offline_host(e.tmp / 'restore-host') as host:
        e.native_host = host

        class Connection:
            def __init__(self):
                self.calls = []
                self.waits = []

            def call(self, method, *, wait=None, **params):
                assert 'wait' not in params      # a transport option, never a host parameter
                self.calls.append((method, copy.deepcopy(params)))
                self.waits.append((method, wait))
                answer = asyncio.run(host.dispatch({'method': method, 'params': params}))
                if method == 'state':
                    e.sources.records = [copy.deepcopy(answer)]
                return answer
        e.restore_host = Connection()
        yield e
    old.close()


def test_restore_claude_bytes_modes_mtimes_rebased_paths_and_subagent_key(claude_restore):
    e = claude_restore
    path = Path(e.settings.originals_dir) / '2026-10' / (CC.replace(':', '-') + '.tar.gz')
    original = h.read_original(path)
    original_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    result = t.restore(CC + '/agent-child', con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)
    assert result['key'] == CC and result['conversations'][0]['outcome'] == 'restored'
    assert set(result['history_cleared']) == {CC, CC + '/agent-child'}
    for name, data in original['members'].items():
        if name in ('manifest.json', 'host-record.json'):
            continue
        parts = name.split('/')
        target = (e.sources.projects if parts[0] == 'projects' else e.native_host.root).joinpath(*parts[1:])
        assert target.read_bytes() == data and target.stat().st_mode & 0o777 == 0o600
        if name in original['transcripts']:
            assert target.stat().st_mtime_ns == original['transcripts'][name]['mtime_ns']
    state = e.restore_host.call('state', execution_id='cc-' + UUID)
    assert not state.get('archived') and not state.get('forget_pending')
    assert state['state'] == 'exited' and state['owner'] == 'gone'
    assert state['run_dir'] == str(e.native_host.root / UUID / 'g000001')
    assert state['native_transcript_path_expected'] == str(e.path)
    for field in ('program', 'labels', 'socket', 'cwd', 'generation'):
        assert state.get(field) == original['record'].get(field)
    assert all(p.stat().st_mode & 0o777 == 0o700 for p in (e.native_host.root / UUID).rglob('*') if p.is_dir())
    assert hashlib.sha256(path.read_bytes()).hexdigest() == original_hash


def test_restore_claude_without_its_run_folder_brings_back_transcript_subagents_and_record(folderless_restore):
    """Its run folder was gone before the trim: peek --original reads the full original, and restore brings back the
    transcript and subagents and reinstates the record without a run folder. The outcome says what the host cannot do
    with it (resume or fork: its launch prompt went with the folder)."""
    import oc_claude_view as C
    e = folderless_restore
    path = Path(e.settings.originals_dir) / '2026-10' / (CC.replace(':', '-') + '.tar.gz')
    original = h.read_original(path)
    assert original['run_folder'] is False and not any(name.startswith('run/') for name in original['members'])
    row = e.con.execute('SELECT * FROM sessions WHERE key=?', (CC,)).fetchone()
    read = C._history_copy('cc-' + UUID, CC, row, e.settings, [], original=True, _history=e.con)
    assert read['copy'] == 'full original' and read['messages']
    result = t.restore(CC + '/agent-child', con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)
    item = result['conversations'][0]
    assert result['key'] == CC and item['outcome'] == 'restored' and item['run_folder'] is False
    assert 'cannot resume or fork' in item['detail'] and 'claude --resume ' + UUID in item['detail']
    assert set(result['history_cleared']) == {CC, CC + '/agent-child'}
    restored = [name for name in original['members'] if name.startswith('projects/')]
    assert len(restored) == 3   # the transcript, the subagent transcript and its meta
    for name in restored:
        target = e.sources.projects.joinpath(*name.split('/')[1:])
        assert target.read_bytes() == original['members'][name] and target.stat().st_mode & 0o777 == 0o600
    state = e.restore_host.call('state', execution_id='cc-' + UUID)
    assert not state.get('archived') and not state.get('forget_pending')
    assert state['state'] == 'exited' and state['owner'] == 'gone'
    assert state['run_dir'] == str(e.native_host.root / UUID / 'g000001') and not (e.native_host.root / UUID).exists()
    assert state['native_transcript_path_expected'] == str(e.path)
    again = t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)['conversations'][0]
    assert again['outcome'] == 'already-restored' and again['run_folder'] is False


@pytest.mark.parametrize('backend', ['opencode', 'claude'])
def test_restore_recapture_equal_body_then_rerun_noop(claude_restore, monkeypatch, backend):
    e = claude_restore
    fake_import(e, monkeypatch)
    key = OC if backend == 'opencode' else CC
    keys = {OC, CHILD_KEY} if backend == 'opencode' else {CC, CC + '/agent-child'}
    assert all(r['outcome'] == 'restored' for r in t.restore(
        key, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)['conversations'])
    e.sources._transcripts = None
    result = h.archive(e.con, h.Selection(sessions=keys), sources=e.sources, telemetry=e.telemetry)
    assert set(result['written']) == keys
    for member in keys:
        row = e.con.execute('SELECT * FROM sessions WHERE key=?', (member,)).fetchone()
        assert row['body_sha256'] == e.before_rows[member]['body_sha256']
        assert row['archive_version'] == e.before_rows[member]['archive_version']
        assert row['restored_at'] is not None
    h.export_archive(e.con, e.settings)
    before, changes, host_changes = restore_snapshot(e), e.con.total_changes, e.native_host.store.db.total_changes
    again = t.restore(key, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)
    assert all(r['outcome'] == 'already-restored' for r in again['conversations'])
    assert not again['exports']['exported'] and not again['history_cleared']
    assert restore_snapshot(e) == before and e.con.total_changes == changes
    assert e.native_host.store.db.total_changes == host_changes


@pytest.mark.parametrize('fixture', ['claude_restore', 'folderless_restore'])
def test_restore_claude_conflict_plans_every_file_before_writing(request, fixture):
    e = request.getfixturevalue(fixture)
    e.path.parent.mkdir(parents=True, exist_ok=True)
    e.path.write_bytes(b'other conversation')
    before = restore_snapshot(e)
    result = t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)
    assert result['conversations'][0]['outcome'] == 'conflict'
    assert restore_snapshot(e) == before and e.native_host.store.get('sessions', UUID) is None
    assert not (e.native_host.root / UUID).exists()


def test_restore_claude_grown_transcript_is_not_overwritten(claude_restore):
    e = claude_restore
    original = h.read_original(Path(e.settings.originals_dir) / '2026-10' / (CC.replace(':', '-') + '.tar.gz'))
    data = original['members'][f'projects/{e.path.parent.name}/{UUID}.jsonl'] + b'new turn\n'
    e.path.write_bytes(data)
    before = (e.path.stat().st_ino, e.path.stat().st_mtime_ns, e.path.stat().st_mode)
    assert t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)['conversations'][0]['outcome'] == 'restored'
    assert e.path.read_bytes() == data and (e.path.stat().st_ino, e.path.stat().st_mtime_ns, e.path.stat().st_mode) == before


def test_restore_claude_forget_pending_and_unreachable_host_write_nothing(claude_restore, monkeypatch):
    e = claude_restore
    rec = copy.deepcopy(e.sources.records[0])
    rec['forget_pending'] = True
    e.native_host.store.put('sessions', UUID, rec)
    before = restore_snapshot(e)
    result = t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)
    assert result['conversations'][0]['outcome'] == 'forget-pending' and restore_snapshot(e) == before

    def unreachable(*args, **kwargs):
        raise OSError('scratch host unreachable')
    monkeypatch.setattr(e.restore_host, 'call', unreachable)
    result = t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)
    assert result['conversations'][0]['outcome'] == 'failed' and restore_snapshot(e) == before


def test_a_restore_waits_out_a_host_restart_for_its_own_reads_and_reinstate(claude_restore):
    """A restore is an explicit control (§10.3): its host reads and `reinstate` opt into the connect wait, so a warm
    gap delays the restore instead of failing it, and no reply is ever turned into a second write."""
    e = claude_restore
    result = t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)
    assert result['conversations'][0]['outcome'] == 'restored'
    waits = e.restore_host.waits
    assert ('health', True) in waits and ('reinstate', True) in waits
    assert all(wait is True for method, wait in waits if method in ('health', 'reinstate', 'state'))


def test_restore_claude_old_host_files_then_same_command_finishes(claude_restore, monkeypatch):
    e = claude_restore
    real = e.restore_host.call

    def old(method, **params):
        answer = real(method, **params)
        if method == 'health':
            answer['implemented'].remove('reinstate')
        return answer
    monkeypatch.setattr(e.restore_host, 'call', old)
    result = t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)
    item = result['conversations'][0]
    assert item['outcome'] == 'waiting-for-host-restart' and item['files_written']
    assert all(text in item['detail'] for text in ('claude --resume', '/synthetic', "Manager's guarded restart", 'same command again'))
    assert not result['history_cleared'] and e.native_host.store.get('sessions', UUID) is None
    monkeypatch.setattr(e.restore_host, 'call', real)
    assert t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)['conversations'][0]['outcome'] == 'restored'


def test_restore_claude_history_waits_for_non_archived_state(claude_restore, monkeypatch):
    e = claude_restore
    real = e.restore_host.call
    reinstated = []

    def pending(method, **params):
        answer = real(method, **params)
        if method == 'reinstate':
            reinstated.append(True)
        if method == 'state' and reinstated:
            answer['archived'] = {'by': 'test'}
        return answer
    monkeypatch.setattr(e.restore_host, 'call', pending)
    result = t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)
    assert result['conversations'][0]['outcome'] == 'failed' and not result['history_cleared']
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (CC,)).fetchone()[0] is not None
    monkeypatch.setattr(e.restore_host, 'call', real)
    assert t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)['conversations'][0]['outcome'] == 'restored'


@pytest.mark.parametrize('fixture', ['claude_restore', 'folderless_restore'])
@pytest.mark.parametrize('point', ['first-file', 'all-files', 'reinstate', 'mark-restored'])
def test_restore_claude_kill_points_complete_on_rerun(request, monkeypatch, point, fixture):
    e = request.getfixturevalue(fixture)
    if point == 'first-file':
        real = t._restore_link_file

        def interrupted(*args):
            real(*args)
            raise RestoreInterrupted()
        monkeypatch.setattr(t, '_restore_link_file', interrupted)
    elif point == 'mark-restored':
        real = h.export_archive

        def interrupted(*args):
            raise RestoreInterrupted()
        monkeypatch.setattr(h, 'export_archive', interrupted)
    else:
        real = e.restore_host.call

        def interrupted(method, **params):
            if method == 'reinstate':
                if point == 'reinstate':
                    real(method, **params)
                raise RestoreInterrupted()
            return real(method, **params)
        monkeypatch.setattr(e.restore_host, 'call', interrupted)
    with pytest.raises(RestoreInterrupted):
        t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)
    if point == 'first-file':
        monkeypatch.setattr(t, '_restore_link_file', real)
    elif point == 'mark-restored':
        monkeypatch.setattr(h, 'export_archive', real)
    else:
        monkeypatch.setattr(e.restore_host, 'call', real)
    assert t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)['conversations'][0]['outcome'] == 'restored'
    assert t.restore(CC, con=e.con, settings=e.settings, sources=e.sources, host=e.restore_host)['conversations'][0]['outcome'] == 'already-restored'


def test_restore_two_terminals_link_race_and_sqlite_reconcile(trimmed, monkeypatch):
    e = trimmed
    e.path.unlink()
    shutil.rmtree(e.path.with_suffix(''))
    shutil.rmtree(e.tmp / 'state' / UUID)
    root = e.tmp / 'concurrent-host'
    records = {}

    class Host:
        def call(self, method, *, wait=None, **params):
            assert 'wait' not in params
            if method == 'health':
                return {'state_root': str(root), 'implemented': ['reinstate']}
            if method == 'state':
                if not records:
                    from claude_headless.errors import EXECUTION_NOT_FOUND, coded
                    raise coded(ValueError('unknown exact execution ID'), EXECUTION_NOT_FOUND)
                return copy.deepcopy(records[UUID])
            assert method == 'reinstate'
            new = {**params['record'], 'run_dir': str(root / UUID / 'g000001'),
                   'native_transcript_path_expected': str(e.path), 'state': 'exited', 'owner': 'gone'}
            records.setdefault(UUID, new)
            return {'reinstated': True, 'from': 'record'}
    barrier, real_link = threading.Barrier(2), os.link
    local = threading.local()

    def simultaneous_link(source, target):
        if not getattr(local, 'linked', False):
            local.linked = True
            barrier.wait(10)
        return real_link(source, target)
    monkeypatch.setattr(h.os, 'link', simultaneous_link)

    def terminal():
        con = h.open_archive(e.settings.archive_path)
        try:
            return t.restore(CC, con=con, settings=e.settings, sources=e.sources, host=Host())
        finally:
            con.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: terminal(), range(2)))
    assert all(result['conversations'][0]['outcome'] in ('restored', 'already-restored') for result in results)
    assert not [p for p in e.tmp.rglob('*.tmp')]
