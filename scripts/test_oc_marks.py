"""M1–M16 + M12b: scratch-only cut-over, source preservation and recovery."""
from copy import deepcopy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

import oc_marks as marks
import mark_files
from oc_history_settings import load
from oc_pins import SessionPins
import oc_seal_ledger


KEY = 'program:ABC123'
UUID = '11111111-2222-4333-8444-555555555555'


@pytest.fixture
def env(tmp_path, monkeypatch):
    config = tmp_path / 'history.json'
    config.write_text(json.dumps({key: str(tmp_path / value) for key, value in (
        ('library_dir', 'library'), ('lock_dir', 'locks'),
        ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    settings = load()
    Path(settings.library_dir).mkdir()
    return SimpleNamespace(root=tmp_path, state=tmp_path / 'old-state', settings=settings,
                           library=Path(settings.app_marks_dir), base=Path(settings.cutover_dir) / 'base')


def put(path, document=None, *, raw=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw if raw is not None else (json.dumps(document, ensure_ascii=False, indent=2) + '\n').encode())
    return path


def source(env, name, document=None, *, raw=None, core=None):
    path = env.state / marks._relative(name)
    if core:
        path /= core + '.json'
    return put(path, document, raw=raw)


def library(env, name, document=None, *, raw=None, core=None):
    path = Path(env.settings.mark_path(name))
    if core:
        path /= core + '.json'
    return put(path, document, raw=raw)


def read(env, name, *, core=None):
    path = Path(env.settings.mark_path(name))
    return json.loads((path / (core + '.json') if core else path).read_bytes())


def run(env, **flags):
    return marks.cutover(env.settings, from_state=env.state, clock=lambda: 1000.25, **flags)


def last_run(env):
    path = Path(env.settings.cutover_dir) / 'runs.jsonl'
    return json.loads(path.read_text().splitlines()[-1])


def row(env, name):
    return next(item for item in last_run(env)['stores'] if item['store'] == name)


def seal(core, at, *, sealed_at=None):
    return json.dumps({'core': core, 'at': at, 'sealed_at': at if sealed_at is None else sealed_at,
                       'seal': None, 'by': 'backfill'}, separators=(',', ':')) + '\n'


def roots(*keys, limit=30):
    return {'schemaVersion': 1, 'limit': limit,
            'roots': [{'key': key, 'entries': [{'id': 1, 'handle': '[ap:ROOT01]', 'how': 'node'}],
                       'cursor': 0, 'note': 'kept verbatim', 'visited': index} for index, key in enumerate(keys)]}


def all_sources(env):
    source(env, 'stars', {'schemaVersion': 1, 'pins': {KEY: {'pinned_at': 1}}})
    source(env, 'showcase', {'schemaVersion': 1, 'showcase': {KEY: {'pinned_at': 2}}})
    source(env, 'names', {'schemaVersion': 1, 'names': {UUID: {'name': 'Manager-Session-1', 'named_at': 3}}})
    source(env, 'first_messages', {'schemaVersion': 1, 'messages': {'manager': 'Saved {N}'}})
    source(env, 'view_roots', roots('node:ap:ROOT01'))
    source(env, 'cards', raw=b' { "core": "ABC123", "title": "raw card", "resumed_at": null }\n', core='ABC123')
    source(env, 'seals', raw=seal('ABC123', 10).encode())


def file_bytes(folder):
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob('*') if path.is_file()}


def test_m1_every_wsl_only_store_arrives_in_order(env, capsys):
    all_sources(env)
    assert run(env) == 0
    assert read(env, 'stars')['pins'] == {KEY: {'pinned_at': 1}}
    assert read(env, 'stars')['lineage'] == {'from': 'cutover', 'at': 1000.25}
    assert read(env, 'showcase')['showcase'] == {KEY: {'pinned_at': 2}}
    assert read(env, 'names')['names'][UUID]['name'] == 'Manager-Session-1'
    assert read(env, 'first_messages')['messages'] == {'manager': 'Saved {N}'}
    assert read(env, 'view_roots') == roots('node:ap:ROOT01')
    card = Path(env.settings.mark_path('cards')) / 'ABC123.json'
    assert card.read_bytes() == (env.state / marks._relative('cards') / 'ABC123.json').read_bytes()
    assert Path(env.settings.mark_path('seals')).read_bytes() == (env.state / marks._relative('seals')).read_bytes()
    assert [entry['store'] for entry in last_run(env)['stores']] == list(marks.STORE_ORDER)
    assert all(entry['wsl_entries'] == 1 and entry['library_before'] == 0 and entry['library_after'] == 1
               for entry in last_run(env)['stores'])
    assert not Path(env.settings.mark_path('bookmarks')).exists()
    assert not list(env.library.rglob('*.lock'))
    assert not (env.base / marks._relative('seals')).exists()
    assert 'old WSL files: read only, not modified' in capsys.readouterr().out


def test_m2_library_only_marks_are_kept(env):
    all_sources(env)
    library(env, 'stars', {'schemaVersion': 1, 'pins': {'program:LIB001': {'pinned_at': 9}}})
    library(env, 'showcase', {'schemaVersion': 1, 'showcase': {'program:LIB001': {'pinned_at': 9}}})
    library(env, 'names', {'schemaVersion': 1, 'names': {'22222222-2222-4333-8444-555555555555': {'name': 'Library'}}})
    library(env, 'first_messages', {'schemaVersion': 1, 'messages': {'subSession': 'Library'}})
    library(env, 'view_roots', roots('node:ap:LIB001', limit=50))
    card = library(env, 'cards', {'core': 'LIB001', 'title': 'Library'}, core='LIB001')
    before = card.read_bytes()
    assert run(env) == 0
    assert read(env, 'stars')['pins']['program:LIB001'] == {'pinned_at': 9}
    assert read(env, 'showcase')['showcase']['program:LIB001'] == {'pinned_at': 9}
    assert len(read(env, 'names')['names']) == 2
    assert read(env, 'first_messages')['messages'] == {'subSession': 'Library', 'manager': 'Saved {N}'}
    assert {r['key'] for r in read(env, 'view_roots')['roots']} == {'node:ap:LIB001', 'node:ap:ROOT01'}
    assert read(env, 'view_roots')['limit'] == 50
    assert card.read_bytes() == before


def test_m3_retained_keep_and_unknown_entry_fields_are_exact(env):
    kept = {'pinned_at': 12.5, 'mark': 'keep', 'unknown': {'雪': [1, None, True]}}
    retired = {'pinned_at': 4, 'mark': 'keep', 'note': 'retained'}
    source(env, 'stars', {'schemaVersion': 1, 'pins': {KEY: kept},
                           'retained': {KEY: {'pinned_at': 99}, 'program:OLD001': retired}})
    assert run(env) == 0
    document = read(env, 'stars')
    assert document['pins'] == {KEY: kept}
    assert document['retained'] == {'program:OLD001': retired}
    assert not (document['pins'].keys() & document['retained'].keys())


def test_m4_library_removal_after_run_one_is_not_resurrected(env):
    """The JSON cut-over is a one-time import now: clearing a pin in the live engine store after
    run one stays cleared through a second run, and only the retired document keeps the entry."""
    from test_oc_history import seed_mark_store
    source(env, 'stars', {'schemaVersion': 1, 'pins': {KEY: {'pinned_at': 1, 'mark': 'keep'}}})
    assert run(env, no_lineage=True) == 0
    seed_mark_store()
    pins = SessionPins()
    pins.set(KEY)
    pins.mark(KEY, 'keep')
    pins.set(KEY, False)
    assert run(env) == 0
    assert pins.all() == {}
    # Retention is the cleared program row in the mark store, never a section of the JSON document.
    assert pins.retained()[KEY]['mark'] == 'keep'
    assert row(env, 'stars')['conflicts'] == []


def test_m5_old_pane_add_remove_keep_arrive_with_a_consistent_raw_base(env, monkeypatch):
    initial = {'schemaVersion': 1, 'pins': {KEY: {'pinned_at': 1}, 'program:KEEP01': {'pinned_at': 2}}}
    path = source(env, 'stars', initial)
    initial_bytes = path.read_bytes()
    changed = deepcopy(initial)
    changed['retained'] = {KEY: changed['pins'].pop(KEY)}
    changed['pins']['program:KEEP01']['mark'] = 'keep'
    changed['pins']['program:NEW001'] = {'pinned_at': 3}
    owner, replaced = mark_files.read_document, []

    def atomic_old_pane_replace(inode):
        answer = owner(inode)
        if not replaced and str(inode).startswith('/proc/self/fd/') and os.readlink(inode) == str(path):
            replacement = path.with_name('.old-pane.tmp')
            put(replacement, changed)
            os.replace(replacement, path)
            replaced.append(True)
        return answer

    monkeypatch.setattr(mark_files, 'read_document', atomic_old_pane_replace)
    assert run(env, no_lineage=True) == 0
    assert replaced
    assert (env.base / marks._relative('stars')).read_bytes() == initial_bytes
    assert read(env, 'stars')['pins'] == initial['pins']
    monkeypatch.setattr(mark_files, 'read_document', owner)
    assert run(env) == 0
    document = read(env, 'stars')
    assert document['pins'] == changed['pins'] and document['retained'] == changed['retained']
    assert row(env, 'stars')['wsl_changes_applied'] == 3


def test_m6_conflicts_keep_library_presence_and_later_card_resume(env, capsys):
    source(env, 'stars', {'schemaVersion': 1, 'pins': {KEY: {'pinned_at': 1}, 'program:CLEAR1': {'pinned_at': 2}}})
    card_source = source(env, 'cards', {'core': 'ABC123', 'title': 'Base', 'resumed_at': 1}, core='ABC123')
    assert run(env, no_lineage=True) == 0
    current = read(env, 'stars')
    current['pins'][KEY]['note'] = 'Library'
    current['pins'].pop('program:CLEAR1')
    library(env, 'stars', current)
    source(env, 'stars', {'schemaVersion': 1, 'pins': {KEY: {'pinned_at': 1, 'note': 'WSL'},
                                                      'program:CLEAR1': {'pinned_at': 2, 'note': 'WSL changed'}}})
    put(card_source, {'core': 'ABC123', 'title': 'WSL', 'resumed_at': 7})
    library(env, 'cards', {'core': 'ABC123', 'title': 'Library', 'resumed_at': 5}, core='ABC123')
    assert run(env) == 0
    assert read(env, 'stars')['pins'][KEY]['note'] == 'Library'
    assert read(env, 'stars')['pins']['program:CLEAR1']['note'] == 'WSL changed'
    assert set(row(env, 'stars')['conflicts']) == {KEY, 'program:CLEAR1'}
    assert read(env, 'cards', core='ABC123') == {'core': 'ABC123', 'title': 'Library', 'resumed_at': 7}
    assert row(env, 'cards')['conflicts'] == ['ABC123']
    assert 'program:CLEAR1' in capsys.readouterr().out
    card_source.unlink()
    assert run(env) == 0
    assert read(env, 'cards', core='ABC123')['title'] == 'Library'  # a card is never deleted
    assert not (env.base / marks._relative('cards') / 'ABC123.json').exists()


def test_m7_rerun_publishes_nothing_and_keeps_every_byte(env, monkeypatch, capsys):
    all_sources(env)
    assert run(env) == 0
    before = file_bytes(env.library), file_bytes(env.base)
    calls, publish = [], mark_files.publish

    def observe(path, data):
        calls.append(path)
        return publish(path, data)

    monkeypatch.setattr(mark_files, 'publish', observe)
    capsys.readouterr()
    assert run(env) == 0
    assert calls == []
    assert (file_bytes(env.library), file_bytes(env.base)) == before
    assert capsys.readouterr().out.count('no change') == 7


def test_m8_old_wsl_files_stay_byte_identical(env):
    all_sources(env)
    before = {name: hashlib.sha256(data).hexdigest() for name, data in file_bytes(env.state).items()}
    assert run(env, no_lineage=True) == run(env) == run(env) == 0
    after = {name: hashlib.sha256(data).hexdigest() for name, data in file_bytes(env.state).items()}
    assert after == before


@pytest.mark.parametrize('case', ['absent', 'ordered', 'out-of-order'])
def test_m9_ledger_stable_merge_exact_absent_and_file_order(env, case):
    if case == 'absent':
        incoming = (seal('ABC123', 30) + seal('ABC123', 30)).replace('\n', '\r\n').encode()
        current = None
    elif case == 'ordered':
        incoming = (seal('ABC123', 10) + '{"note":"inherits","at":"not numeric"}\n' + seal('OTHER1', 30)).encode()
        current = (seal('ABC123', 20) + seal('THIRD1', 40)).encode()
    else:
        incoming = (seal('ABC123', 30) + seal('OTHER1', 5) + '{"note":"inherits"}\n').encode()
        current = (seal('LIB001', 20) + seal('LIB002', 35)).encode()
    source(env, 'seals', raw=incoming)
    if current is not None:
        library(env, 'seals', raw=current)
    assert run(env) == 0
    path = Path(env.settings.mark_path('seals'))
    merged = path.read_bytes()
    if current is None:
        assert merged == incoming
    else:
        lines = merged.decode().splitlines()
        for sequence in (incoming.decode().splitlines(), current.decode().splitlines()):
            positions = [lines.index(line) for line in sequence]
            assert positions == sorted(positions)
        if case == 'ordered':
            assert [at for _, at in marks._ledger_lines(merged)] == [10, 10, 20, 30, 40]
            assert oc_seal_ledger.read()['ABC123']['at'] == 20
        else:
            assert len(lines) == 5  # no line is lost to a clock backstep
    assert run(env) == 0
    assert path.read_bytes() == merged
    assert row(env, 'seals')['taken_from_wsl'] == 0


def test_m10_lineage_only_after_source_merge_and_plain_pass(env):
    library(env, 'stars', {'schemaVersion': 1, 'pins': {KEY: {'pinned_at': 1}}})
    assert run(env) == 0
    assert 'lineage' not in read(env, 'stars')  # no WSL star source
    source(env, 'stars', {'schemaVersion': 1, 'pins': {}})
    assert run(env, no_lineage=True) == 0
    assert 'lineage' not in read(env, 'stars')
    assert run(env) == 0
    assert read(env, 'stars')['lineage'] == {'from': 'cutover', 'at': 1000.25}
    document = read(env, 'stars')
    document['lineage'] = {'from': 'fresh-start', 'at': 7, 'extra': 'verbatim'}
    library(env, 'stars', document)
    before = Path(env.settings.mark_path('stars')).read_bytes()
    assert run(env) == 0
    assert Path(env.settings.mark_path('stars')).read_bytes() == before


@pytest.mark.parametrize('side', ['source', 'library', 'base'])
@pytest.mark.parametrize('problem', ['unreadable', 'unparseable', 'non-object'])
def test_m11_bad_side_errors_only_that_store_without_advancing_base(env, monkeypatch, side, problem):
    paths = {
        'source': source(env, 'stars', {'schemaVersion': 1, 'pins': {KEY: {'pinned_at': 1}}}),
        'library': library(env, 'stars', {'schemaVersion': 1, 'pins': {KEY: {'pinned_at': 2}}}),
        'base': put(env.base / marks._relative('stars'), {'schemaVersion': 1, 'pins': {}}),
    }
    source(env, 'showcase', {'schemaVersion': 1, 'showcase': {KEY: {'pinned_at': 9}}})
    if problem != 'unreadable':
        paths[side].write_bytes(b'{' if problem == 'unparseable' else b'[]')
    before = paths['library'].read_bytes(), paths['base'].read_bytes()
    original_open = Path.open

    def denied(path, *args, **kwargs):
        if path == paths[side]:
            raise PermissionError('injected read denial')
        return original_open(path, *args, **kwargs)

    if problem == 'unreadable':
        monkeypatch.setattr(Path, 'open', denied)
    assert run(env) == 1
    monkeypatch.setattr(Path, 'open', original_open)
    assert (paths['library'].read_bytes(), paths['base'].read_bytes()) == before
    assert row(env, 'stars')['status'] == 'error'
    assert read(env, 'showcase')['showcase'] == {KEY: {'pinned_at': 9}}


def test_m12_kill_after_library_before_base_converges(env, monkeypatch):
    class SimulatedKill(BaseException):
        pass
    source(env, 'stars', {'schemaVersion': 1, 'pins': {KEY: {'pinned_at': 1}}})
    base = env.base / marks._relative('stars')
    publish = mark_files.publish

    def killed(path, data):
        if Path(path) == base:
            raise SimulatedKill()
        return publish(path, data)

    monkeypatch.setattr(mark_files, 'publish', killed)
    with pytest.raises(SimulatedKill):
        run(env)
    before = Path(env.settings.mark_path('stars')).read_bytes()
    assert not base.exists()
    monkeypatch.setattr(mark_files, 'publish', publish)
    assert run(env) == 0
    assert base.read_bytes() == (env.state / marks._relative('stars')).read_bytes()
    assert Path(env.settings.mark_path('stars')).read_bytes() == before
    assert row(env, 'stars')['taken_from_wsl'] == 0


def test_m12b_base_publish_io_error_reports_partial_and_other_stores_continue(env, monkeypatch, capsys):
    all_sources(env)
    base = env.base / marks._relative('stars')
    publish, attempts = mark_files.publish, []

    def failed(path, data):
        if Path(path) == base:
            attempts.append(path)
            raise OSError('base I/O fault')
        return publish(path, data)

    monkeypatch.setattr(mark_files, 'publish', failed)
    assert run(env) == 1
    assert len(attempts) == 1 and not base.exists()
    assert row(env, 'stars')['status'] == 'error'
    assert row(env, 'stars')['step'] == 'Library published; base not advanced'
    assert 'Library published; base not advanced' in capsys.readouterr().out
    assert read(env, 'showcase')['showcase'] == {KEY: {'pinned_at': 2}}
    before = Path(env.settings.mark_path('stars')).read_bytes()
    monkeypatch.setattr(mark_files, 'publish', publish)
    assert run(env) == 0
    assert base.exists() and row(env, 'stars')['base_changed'] is True
    assert row(env, 'stars')['wsl_changes_applied'] == 0
    assert Path(env.settings.mark_path('stars')).read_bytes() == before


def test_m13_retired_marks_are_never_opened(env, monkeypatch):
    source(env, 'stars', {'schemaVersion': 1, 'pins': {KEY: {'pinned_at': 1}}})
    retired = Path(env.settings.library_dir) / 'marks'
    put(retired / 'session-pins.json', {'pins': {'program:OLD001': {'pinned_at': 9}}})
    original_open = Path.open

    def guarded(path, *args, **kwargs):
        assert not path.is_relative_to(retired), 'cut-over read the retired mirror'
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', guarded)
    assert run(env) == 0
    assert set(read(env, 'stars')['pins']) == {KEY}


def test_m14_missing_library_exits_two_and_creates_nothing(env):
    Path(env.settings.library_dir).rmdir()
    assert run(env) == 2
    assert not Path(env.settings.library_dir).exists()
    assert not Path(env.settings.lock_dir).exists()


def test_m15_star_step_waits_on_the_writers_wsl_lock(env, monkeypatch):
    source(env, 'stars', {'schemaVersion': 1, 'pins': {KEY: {'pinned_at': 1}}})
    lock = Path(env.settings.mark_lock('stars'))
    lock.parent.mkdir(parents=True)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    attempted, result, errors = threading.Event(), [], []
    flock = fcntl.flock

    def observed(handle, operation):
        if os.readlink(f'/proc/self/fd/{handle}') == str(lock):
            attempted.set()
        return flock(handle, operation)

    def work():
        try:
            result.append(run(env))
        except BaseException as error:
            errors.append(error)

    monkeypatch.setattr(fcntl, 'flock', observed)
    worker = threading.Thread(target=work)
    try:
        worker.start()
        assert attempted.wait(5), errors
        worker.join(.2)
        assert worker.is_alive()
        assert not Path(env.settings.mark_path('stars')).exists()
    finally:
        os.close(fd)
        worker.join(10)
    assert not worker.is_alive() and errors == [] and result == [0]


@pytest.mark.parametrize('state', ['absent', 'no-lineage', 'lineaged', 'unreadable', 'unparseable'])
def test_m16_fresh_start_preserves_entries_and_never_reads_wsl(env, monkeypatch, state):
    source(env, 'stars', {'schemaVersion': 1, 'pins': {'program:WSL001': {'pinned_at': 1}}})
    monkeypatch.setattr(marks, 'LEGACY_STATE', str(env.state))
    document = {'schemaVersion': 1, 'pins': {KEY: {'pinned_at': 2, 'mark': 'keep'}},
                'retained': {'program:OLD001': {'pinned_at': 3}}}
    if state == 'lineaged':
        document['lineage'] = {'from': 'cutover', 'at': 7}
    path = Path(env.settings.mark_path('stars'))
    if state != 'absent':
        library(env, 'stars', document)
    if state == 'unparseable':
        path.write_bytes(b'{broken')
    before = path.read_bytes() if path.exists() else None
    original_open = Path.open

    def guarded(target, *args, **kwargs):
        assert not target.is_relative_to(env.state), '--fresh-start read WSL'
        if state == 'unreadable' and target == path:
            raise PermissionError('denied')
        return original_open(target, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', guarded)
    answer = marks.cutover(env.settings, fresh_start=True, clock=lambda: 100)
    monkeypatch.setattr(Path, 'open', original_open)
    if state in ('unreadable', 'unparseable'):
        assert answer == 1 and path.read_bytes() == before
    elif state == 'lineaged':
        assert answer == 0 and path.read_bytes() == before
    else:
        assert answer == 0
        saved = read(env, 'stars')
        assert saved['lineage'] == {'from': 'fresh-start', 'at': 100}
        assert saved['pins'] == ({} if state == 'absent' else document['pins'])
        assert saved.get('retained', {}) == ({} if state == 'absent' else document['retained'])
    assert not env.base.exists()


@pytest.mark.parametrize('other', [['--no-lineage'], ['--from-state', 'somewhere']])
def test_m16_fresh_start_bad_combinations_are_usage_errors(env, other):
    assert marks.main(['cutover', '--fresh-start', *other]) == 2
    assert not env.library.exists() and not Path(env.settings.lock_dir).exists()
