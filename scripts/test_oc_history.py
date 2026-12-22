"""Retained offline History invariants after the Room capture rebuild."""
import json
from pathlib import Path
import sqlite3
import zlib

import pytest

import oc_history as h
import oc_history_settings

NATIVE = '11111111-2222-4333-8444-555555555555'
CC = 'claude:cc-' + NATIVE
AT = 1790858096789


def write_one(con, settings, *, at=AT):
    reduced = h.Reduced(
        turns=[h.turn('user', at, 'Exact native text', 'native-message')],
        created_at=at, last_at=at,
        witness=h.compact({'kind': 'claude-transcript', 'ino': 1, 'mtime_ns': 1,
                           'size': 1, 'last_uuid': 'native-message'}))
    row = h._archive_row(CC, 'claude', 'cc-' + NATIVE, None, reduced,
                         source_json=h.compact({'kind': 'claude_transcript'}))
    h.write_session(con, row, reduced, settings=settings)
    return reduced


@pytest.mark.parametrize('grain,at,label', [('month', AT, '2026-10'),
                                           ('year', AT, '2026'), ('month', None, 'unknown')])
def test_export_rebuild_and_seed_use_only_offline_images(tmp_path, grain, at, label):
    from dataclasses import replace
    settings = replace(oc_history_settings.load(), export_grain=grain)
    con = h.open_archive(settings.archive_path)
    try:
        reduced = write_one(con, settings, at=at)
        first = h.export_archive(con, settings)
        assert [item['period'] for item in first['exported']] == [label]
        assert h.export_archive(con, settings)['exported'] == []
        target = tmp_path / 'rebuilt/archive.sqlite3'
        h.rebuild(settings.export_dir, target)
        rebuilt = h.open_archive(target, readonly=True)
        try:
            assert h.stored_turns(rebuilt, CC)[1] == reduced.turns
            assert rebuilt.execute('SELECT created_at FROM sessions').fetchone()[0] == at
        finally:
            rebuilt.close()
        seeded_settings = replace(settings, archive_path=str(tmp_path / 'seeded/archive.sqlite3'))
        assert h.seed_missing(seeded_settings)['sessions'] == 1
        assert h.seed_missing(seeded_settings) is None
    finally:
        con.close()


@pytest.mark.parametrize('fault,reason', [('missing', 'body-missing'), ('codec', 'body-corrupt'),
    ('hash', 'body-corrupt'), ('count', 'body-corrupt'), ('version', 'version-unknown')])
def test_stored_turns_keeps_integrity_refusals(fault, reason):
    settings = oc_history_settings.load()
    con = h.open_archive(':memory:')
    try:
        write_one(con, settings)
        if fault == 'missing':
            con.execute('DELETE FROM bodies')
        elif fault == 'codec':
            con.execute('PRAGMA ignore_check_constraints=ON')
            con.execute("UPDATE bodies SET codec='not the codec'")
        elif fault == 'hash':
            con.execute("UPDATE sessions SET body_sha256='wrong'")
        elif fault == 'count':
            con.execute('UPDATE sessions SET turns=2')
        else:
            con.execute('UPDATE sessions SET archive_version=999')
        with pytest.raises(h.BodyUnreadable) as error:
            h.stored_turns(con, CC)
        assert error.value.reason == reason
    finally:
        con.close()


def test_declared_schema_migration_preserves_body_and_null_clocks(tmp_path):
    settings = oc_history_settings.load()
    con = h.open_archive(settings.archive_path)
    write_one(con, settings, at=None)
    before = con.execute('SELECT body FROM bodies').fetchone()[0]
    h.meta_set(con, 'schema_version', 3)
    con.close()
    with pytest.raises(h.ArchiveMigrationRequired):
        h.open_archive(settings.archive_path, readonly=True)
    con = h.open_archive(settings.archive_path)
    try:
        assert h.meta_get(con, 'schema_version') == '4'
        assert con.execute('SELECT body FROM bodies').fetchone()[0] == before
        assert con.execute('SELECT created_at,last_at FROM sessions').fetchone()[:] == (None, None)
        assert len(h.stored_turns(con, CC)[1]) == 1
    finally:
        con.close()


def test_valid_turns_accepts_legacy_and_classifier_free_bodies():
    native = [h.turn('user', None, 'Native text', 'native-id')]
    assert h.valid_turns(native)
    legacy = [{**native[0], 'origin': 'steer', 'author_kind': 'dan', 'segments': [
        {'kind': 'said', 'start': 0, 'end': 11, 'item_key': None}]}]
    assert h.valid_turns(legacy)
    assert not h.valid_turns([{**native[0], 'seq': 2}])
    assert not h.valid_turns([{**native[0], 'author_kind': 'invented speaker'}])
    assert not h.valid_turns([{**native[0], 'segments': [
        {'kind': 'said', 'start': 0, 'end': 1000, 'item_key': None}]}])


def test_absent_native_usage_is_not_synthesized_as_zero_tokens():
    unknown = {'id': 'msg_native', 'type': 'assistant',
               'content': [{'type': 'text', 'text': 'Native answer'}]}
    known = {'id': 'msg_known', 'type': 'assistant', 'cost': 2.0,
             'tokens': {'input': 1, 'output': 2, 'reasoning': 0, 'cache': {'read': 0, 'write': 0}},
             'content': [{'type': 'text', 'text': 'Another native answer'}]}
    reduced = h.reduce_opencode({'id': 'ses_native', 'time': {}}, [unknown, known])
    assert reduced.tokens is None and reduced.cost is None
    assert reduced.created_at is None and reduced.last_at is None


def test_export_carries_never_seen_conversations_instead_of_losing_them(tmp_path):
    from dataclasses import replace
    settings = oc_history_settings.load()
    first = h.open_archive(settings.archive_path)
    try:
        write_one(first, settings)
        h.export_archive(first, settings)
    finally:
        first.close()
    other = h.open_archive(tmp_path / 'other/archive.sqlite3')
    try:
        h._remember_export_periods(other, ['2026-10'])
        result = h.export_archive(other, settings)
        assert not result['failures']
        values = h._read_period(Path(settings.export_dir) / 'session-history-2026-10.jsonl.gz')
        assert [item['key'] for item in values if item['type'] == 'session'] == [CC]
        assert values[0]['carried'] == 1
    finally:
        other.close()


def test_facts_backfill_can_read_the_validated_original_without_a_live_copy(tmp_path, monkeypatch):
    from test_history_restore import original_file
    settings = oc_history_settings.load()
    con = h.open_archive(settings.archive_path)
    try:
        reduced = write_one(con, settings)
        folder = Path(settings.originals_dir) / '2026-10'
        folder.mkdir(parents=True)

        def witness(manifest, files):
            manifest['witnesses'][CC] = json.loads(reduced.witness)

        original_file(folder, 'claude', mutate=witness)
        calls = []

        def facts(backend, key, **kwargs):
            calls.append((backend, key, kwargs))
            return {'v': 1, 'turns': [], 'tool_calls': []}

        class MissingNative:
            def live_witness(self, row):
                raise FileNotFoundError('the earlier trimmed transcript is absent')

        monkeypatch.setattr(h, 'compact_facts', facts)
        report = h.backfill_facts(con, settings, sources=MissingNative())
        assert report['written'] == 1
        assert calls[0][0:2] == ('claude', CC)
        assert calls[0][2]['source'] == 'original'
        assert calls[0][2]['transcript_bytes'] == b'{"type":"user"}\n'
        assert json.loads(h.meta_get(con, 'export_stale_periods')) == ['2026-10']
    finally:
        con.close()


def test_read_original_claude_runtime_channels_legacy_valid_and_empty_stdout(tmp_path):
    """P6: read_original preserves legacy Claude v1 originals and validates new runtime_channels metadata."""
    from test_history_restore import original_file

    # 1. Legacy v1 Claude original without runtime_channels stays supported.
    legacy_dir = tmp_path / 'legacy_ok'
    legacy_dir.mkdir()
    legacy_path = original_file(legacy_dir, 'claude')
    legacy_parsed = h.read_original(legacy_path)
    assert legacy_parsed['manifest']['format_version'] == 1
    assert 'runtime_channels' not in legacy_parsed['manifest']
    assert legacy_parsed['runtime_channels'] == []

    # 2. New v1 Claude original with empty runtime_channels: [].
    empty_dir = tmp_path / 'empty_chan'
    empty_dir.mkdir()
    empty_path = original_file(
        empty_dir,
        'claude',
        mutate=lambda manifest, _files: manifest.__setitem__('runtime_channels', []),
    )
    empty_parsed = h.read_original(empty_path)
    assert empty_parsed['runtime_channels'] == []

    # 3. New v1 Claude original with typed FIFO metadata and legitimately 0-byte retired stdout.
    fifo_dir = tmp_path / 'with_fifo'
    fifo_dir.mkdir()
    chan_entry = {
        'name': f'run/{NATIVE}/g000001/stdin.fifo',
        'path': f'/state/{NATIVE}/g000001/stdin.fifo',
        'kind': 'fifo',
        'dev': 2049,
        'ino': 987654,
    }

    def add_fifo_and_zero_stdout(manifest, files):
        files[f'run/{NATIVE}/prompt.md'] = b'root prompt'
        files[f'run/{NATIVE}/g000001/stdout.bin'] = b''
        manifest['runtime_channels'] = [chan_entry]

    fifo_path = original_file(fifo_dir, 'claude', mutate=add_fifo_and_zero_stdout)
    fifo_parsed = h.read_original(fifo_path)
    assert fifo_parsed['manifest']['format_version'] == 1
    assert fifo_parsed['runtime_channels'] == [chan_entry]
    assert fifo_parsed['members'][f'run/{NATIVE}/g000001/stdout.bin'] == b''
    assert f'run/{NATIVE}/g000001/stdin.fifo' not in fifo_parsed['members']


@pytest.mark.parametrize(
    'case',
    [
        'not_list',
        'missing_key',
        'extra_bytes_key',
        'wrong_kind',
        'outside_run_ns',
        'other_uuid_ns',
        'traversal_name',
        'relative_path',
        'dotdot_path',
        'dup_name',
        'dup_path',
        'overlap_file_name',
        'overlap_file_path',
        'bool_dev',
        'zero_ino',
        'negative_dev',
        'opencode_backend',
        'tar_fifo_member',
    ],
)
def test_read_original_rejects_malformed_runtime_channels_and_tar_fifos(tmp_path, case):
    """P6: single read_original decoder rejects malformed runtime_channels and special tar payloads."""
    import tarfile
    from test_history_restore import original_file, rewrite_tar

    valid_entry = {
        'name': f'run/{NATIVE}/g000001/stdin.fifo',
        'path': f'/state/{NATIVE}/g000001/stdin.fifo',
        'kind': 'fifo',
        'dev': 2049,
        'ino': 12345,
    }

    if case == 'opencode_backend':
        path = original_file(
            tmp_path,
            'opencode',
            mutate=lambda m, _f: m.__setitem__('runtime_channels', []),
        )
        with pytest.raises(h.OriginalUnusable):
            h.read_original(path)
        return

    if case == 'tar_fifo_member':
        path = original_file(tmp_path, 'claude')

        def add_tar_fifo(items):
            info = tarfile.TarInfo(f'run/{NATIVE}/g000001/stdin.fifo')
            info.type = tarfile.FIFOTYPE
            info.size = 0
            items.append((info, b''))

        rewrite_tar(path, add_tar_fifo)
        with pytest.raises(h.OriginalUnusable):
            h.read_original(path)
        return

    def mutate(manifest, files):
        files[f'run/{NATIVE}/g000001/stdout.bin'] = b'abc'
        if case == 'not_list':
            manifest['runtime_channels'] = {'bad': True}
        elif case == 'missing_key':
            bad = dict(valid_entry)
            del bad['ino']
            manifest['runtime_channels'] = [bad]
        elif case == 'extra_bytes_key':
            bad = dict(valid_entry, bytes=0, sha256='0' * 64)
            manifest['runtime_channels'] = [bad]
        elif case == 'wrong_kind':
            manifest['runtime_channels'] = [dict(valid_entry, kind='socket')]
        elif case == 'outside_run_ns':
            manifest['runtime_channels'] = [dict(valid_entry, name=f'projects/p/{NATIVE}/stdin.fifo')]
        elif case == 'other_uuid_ns':
            manifest['runtime_channels'] = [dict(valid_entry, name='run/other-uuid/g000001/stdin.fifo')]
        elif case == 'traversal_name':
            manifest['runtime_channels'] = [dict(valid_entry, name=f'run/{NATIVE}/../escape/stdin.fifo')]
        elif case == 'relative_path':
            manifest['runtime_channels'] = [dict(valid_entry, path='relative/stdin.fifo')]
        elif case == 'dotdot_path':
            manifest['runtime_channels'] = [dict(valid_entry, path='/state/../escape/stdin.fifo')]
        elif case == 'dup_name':
            manifest['runtime_channels'] = [
                valid_entry,
                dict(valid_entry, path=f'/state/{NATIVE}/g000002/stdin.fifo', ino=12346),
            ]
        elif case == 'dup_path':
            manifest['runtime_channels'] = [
                valid_entry,
                dict(valid_entry, name=f'run/{NATIVE}/g000002/stdin.fifo', ino=12346),
            ]
        elif case == 'overlap_file_name':
            manifest['runtime_channels'] = [dict(valid_entry, name=f'run/{NATIVE}/g000001/stdout.bin')]
        elif case == 'overlap_file_path':
            manifest['runtime_channels'] = [valid_entry]
        elif case == 'bool_dev':
            manifest['runtime_channels'] = [dict(valid_entry, dev=True)]
        elif case == 'zero_ino':
            manifest['runtime_channels'] = [dict(valid_entry, ino=0)]
        elif case == 'negative_dev':
            manifest['runtime_channels'] = [dict(valid_entry, dev=-1)]

    path = original_file(tmp_path, 'claude', mutate=mutate)
    if case == 'overlap_file_path':
        # Inject a regular file entry carrying the exact same disk path as the channel entry.
        def set_overlap_path(items):
            for idx, (member, data) in enumerate(items):
                if member.name == 'manifest.json':
                    doc = json.loads(data.decode('utf-8'))
                    for row in doc['files']:
                        if row['name'] == f'run/{NATIVE}/g000001/stdout.bin':
                            row['path'] = valid_entry['path']
                    items[idx] = (member, json.dumps(doc).encode('utf-8'))

        rewrite_tar(path, set_overlap_path)

    with pytest.raises(h.OriginalUnusable):
        h.read_original(path)

