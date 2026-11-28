"""Line R1 (contract [ap:8QQOSQ] R1.9 item 2): the read-only live proof, ``claude_rows_compare.py --file``, on scratch
copies. It writes nothing beside the store, projects only the conversations it names, each from an empty set, into its
own scratch rows file, and finds that rows file equal to the inline rows verb by verb and through the pane. A planted
difference fails it by path only; a conversation that moves under it is named, never compared; a scratch rows path is
refused inside the live state root."""
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile

import pytest

import claude_rows_compare as proof
from claude_headless import host as host_module
from claude_headless import projector
from claude_headless.store import private_dir
from test_claude_projector_identity import SID, SID2, close, feed, fixture, host_in, other


def inline_store(path):
    """An inline host's store: the synthetic golden fixture and a second conversation, both with ended records."""
    source = fixture('synthetic')
    host = host_in(path, 'inline')
    try:
        feed(host, source)
        other(host, 9)
        for sid, generation in ((SID, source.record['generation']), (SID2, 1)):
            host.store.put('sessions', sid, {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': generation,
                                             'owner': 'gone', 'state': 'exited', 'role': 'Manager', 'cwd': str(path),
                                             'native_input_open': False})
    finally:
        close(host)
    return path / 'state'


def files(root):
    """Every file of the store's folder but the shared-memory index readers use, by content."""
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob('*')) if p.is_file() and not p.name.endswith('-shm')}


@pytest.fixture
def store_root(tmp_path):
    root = inline_store(tmp_path)
    writer = sqlite3.connect(root / 'host.sqlite3')  # as on the live root: the store is held open by its writer
    writer.execute('SELECT 1 FROM meta').fetchone()
    yield root
    writer.close()


def run(root, *extra):
    with tempfile.TemporaryDirectory(prefix='r1-file-proof-', dir='/tmp/opencode') as out:
        result = proof.main(['--file', '--raw-root', str(root), '--idle-seconds', '0', '--out-dir', out, *extra])
        report = json.loads((Path(out) / 'file-report.json').read_text())
        rows_file = sqlite3.connect(Path(out) / 'rows.sqlite3') if (Path(out) / 'rows.sqlite3').exists() else None
        try:
            sets = sorted(r[0] for r in rows_file.execute('SELECT sid FROM row_sets')) if rows_file else []
        finally:
            if rows_file is not None:
                rows_file.close()
    return result, report, sets


def test_the_file_proof_is_read_only_and_finds_the_rows_file_equal(store_root, capsys):
    before = files(store_root)
    result, report, sets = run(store_root, '--sessions', 'all', '--by-origin-rows', '0')
    output = capsys.readouterr().out
    assert result == report['exit'] == 0, output
    assert report['compared_sessions'] == 2 and report['failed'] == [] and sets == sorted((SID, SID2))
    assert report['verbs']['mismatches'] == 0 and report['verbs']['calls'] > 100
    assert report['wire']['exit'] == 0 and report['wire']['replay_sha256'] == report['wire']['file_sha256']
    assert report['projector']['unreadable'] == 0 and report['projector']['behind_sets'] == 0
    assert report['rows_files_beside_store'] == []
    assert files(store_root) == before  # the store, its log and its raw frames: not one byte written


def test_a_planted_difference_fails_by_path_only_and_only_named_sessions_are_projected(store_root, capsys):
    db = sqlite3.connect(store_root / 'host.sqlite3')
    db.execute("UPDATE rows SET body=json_set(body,'$.uuid','PRIVATE-DIFFERENT') WHERE sid=? AND scope='main' AND seq=0",
               (SID,))
    db.commit()
    db.close()
    result, report, sets = run(store_root, '--sessions', SID)
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert result == report['exit'] == 1 and report['verbs']['mismatches'] > 0
    assert sets == [SID]  # the second conversation was never projected
    assert any(line.startswith(f'MISMATCH {SID} rows ') and '/uuid' in line for line in output.splitlines())
    assert 'PRIVATE-DIFFERENT' not in output
    # The rows file was projected from raw, so through the pane it still equals replay: only the legacy row differed.
    assert report['wire']['exit'] == 0


def test_a_conversation_that_moves_under_the_proof_is_named_and_not_compared(store_root, monkeypatch, capsys):
    """The inline host stays up beside the proof, as on the live root (opened first: its start writes its own event),
    and streams one more frame into the second conversation once the Projector has finished."""
    real = projector.main
    host = host_in(store_root.parent, 'inline')

    def then_one_more_frame(fd=None, config=None):
        numbers = real(fd, config)
        store = host.store
        frame = {'type': 'assistant', 'uuid': 'later', 'session_id': SID2,
                 'message': {'role': 'assistant', 'id': 'm-later', 'content': [{'type': 'text', 'text': 'later'}]}}
        raw = (json.dumps(frame) + '\n').encode()
        with store.batch():
            private_dir(store.path(SID2, 1, 'stdout').parent)
            offset = store.append_bytes(SID2, 1, 'stdout', raw)
            store.event(SID2, 1, 'native_frame', {'type': 'assistant'}, 'stdout', offset, len(raw), 1800000900,
                        _frame=raw)
        return numbers

    try:
        monkeypatch.setattr(projector, 'main', then_one_more_frame)
        result, report, _ = run(store_root, '--sessions', 'all')
    finally:
        close(host)
    assert result == report['exit'] == 0, capsys.readouterr().out
    assert {'sid': SID2, 'reason': 'moved:events'} in report['excluded'] and report['compared_sessions'] == 1


def test_a_tombstone_is_named_and_never_projected(store_root):
    """A forgotten record whose events remain (the live store holds such): the Projector never projects or seeds it,
    so the proof names it rather than counting a missing set as a failure."""
    db = sqlite3.connect(store_root / 'host.sqlite3')
    db.execute("UPDATE sessions SET record=json_set(record,'$.archived',json('{\"at\":1,\"by\":\"forget\"}')) WHERE sid=?",
               (SID2,))
    db.commit()
    db.close()
    result, report, sets = run(store_root, '--sessions', 'all')
    assert result == report['exit'] == 0 and report['compared_sessions'] == 1 and sets == [SID]
    assert {'sid': SID2, 'reason': 'tombstone'} in report['excluded'] and report['failed'] == []


def test_a_scratch_rows_path_is_refused_inside_the_live_state_root(store_root, monkeypatch):
    monkeypatch.setattr(host_module, 'STATE_ROOT', store_root)
    names = sorted(p.name for p in store_root.iterdir())
    with pytest.raises(ValueError, match='never inside the live state root'):
        projector.main(None, {'root': str(store_root), 'rows_path': str(store_root / 'proof.sqlite3'),
                              'sessions': [SID], 'until_idle': True})
    with pytest.raises(ValueError, match='never inside the live state root'):
        projector.open_read(store_root, store_root / 'nested' / 'rows.sqlite3')
    with pytest.raises(ValueError, match='until_idle and a scratch rows_path'):
        projector.main(None, {'root': str(store_root), 'sessions': [SID], 'until_idle': True})
    assert sorted(p.name for p in store_root.iterdir()) == names  # nothing made, nothing set aside
