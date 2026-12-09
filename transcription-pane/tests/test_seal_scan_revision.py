"""W2.7: reuse root reads, never seal judgments; no live Workflowy, engine or pane state."""
import scratch_settings  # noqa: F401

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / 'scripts'), str(REPO / 'transcription-pane')]

import oc_seal
import oc_seal_ledger
import oc_seal_status as status
from engine.meta import index
from engine.store import Store
from program_cards import ProgramCards
from seal_queue import SealScan


ROOT_NOTE = ('```yaml\nprogram_interface:\n  schema_version: 1\n  sessions: []\n```\n'
             '```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: done\n```\n')


class Workflowy:
    """The existing depth-zero reader's wire format, with an exact root-read ledger."""

    def __init__(self, cores):
        self.nodes = {f'[ap:{core}]': {
            'id': f'root-{core}', 'name': f'[ap:{core}] Program {core}',
            'note': ROOT_NOTE, 'parent_id': None,
        } for core in cores}
        self.calls = []

    async def call(self, family, verb, params):
        assert (family, verb) == ('node', 'scry')
        assert params['depth'] == 0 and 'include_archives' not in params
        handle = params['root_handle']
        self.calls.append(handle)
        return json.dumps({'success': True, 'root': self.nodes[handle]})


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """Real fixture engine versions; every other input is a fresh local-store double."""
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'engine'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    cores = [f'P{n:05d}' for n in range(100)]
    now = [100_000.0]
    monkeypatch.setattr(status, 'time', SimpleNamespace(time=lambda: now[0]))
    store = Store.open()
    index.ensure(store)
    with store.write('meta') as tx:
        for n, core in enumerate(cores):
            index.put_program(tx, {'handle': f'[ap:{core}]', 'core': core, 'version': n + 1})
    reads = []
    reader = Store.reader

    def read_only(path=None):
        view = reader(path)
        assert view.read_only and view.path == store.path
        reads.append(view.path)
        return view

    monkeypatch.setattr(Store, 'reader', read_only)
    cards = {core: {'title': f'Program {core}', 'result': {'state': 'done', 'at': 1},
                    'owed': {'items': []}} for core in cores}
    sealed, latest, stars = {}, {}, {}
    local_reads = {'cards': [], 'latest': 0, 'stars': []}

    def all_cards(_self, wanted=None):
        local_reads['cards'].append(None if wanted is None else list(wanted))
        return {core: deepcopy(card) for core, card in cards.items() if wanted is None or core in wanted}

    def latest_lines():
        local_reads['latest'] += 1
        return deepcopy(latest)

    def star_counts(wanted):
        local_reads['stars'].append(list(wanted))
        return dict(stars)

    monkeypatch.setattr(ProgramCards, 'all', all_cards)
    monkeypatch.setattr(oc_seal_ledger, 'read', lambda: deepcopy(sealed))
    monkeypatch.setattr(oc_seal_ledger, 'latest', latest_lines)
    monkeypatch.setattr(status, 'session_star_counts', star_counts)
    wf = Workflowy(cores)

    @asynccontextmanager
    async def connected():
        yield wf

    monkeypatch.setattr(oc_seal, 'connected', connected)
    cache = tmp_path / 'state' / 'opencode-companion' / 'pane' / 'seal-roots.json'
    child_calls, child_answers = [], []
    in_child = [False]

    def child(argv, deadline):
        assert argv[:4] == ['nice', '-n', '19', 'bash']
        assert argv[4].endswith('/scripts/oc.sh') and argv[5] == 'seal'
        assert deadline == 300.0
        child_calls.append(list(argv))
        args = oc_seal.parser().parse_args(argv[6:])
        out = io.StringIO()
        in_child[0] = True
        try:
            code = asyncio.run(oc_seal.run_unsealed(args, out))
        finally:
            in_child[0] = False
        data = out.getvalue()
        child_answers.append(json.loads(data))
        return code, data, ''

    def listing(mark=None, path=cache):
        return asyncio.run(status.unsealed(wf, changed_since=mark, root_cache=path))

    def bump(*wanted):
        with store.write('meta') as tx:
            for core in wanted:
                index.bump(tx, f'[ap:{core}]', now[0])

    env = SimpleNamespace(cores=cores, now=now, store=store, engine_reads=reads, wf=wf, cache=cache,
                          cards=cards, sealed=sealed, latest=latest, stars=stars, local_reads=local_reads,
                          child=child, child_calls=child_calls, child_answers=child_answers, in_child=in_child,
                          listing=listing, bump=bump)
    yield env
    store.close()


def test_only_changed_programs_read(rig):
    first = rig.listing()
    assert len(rig.wf.calls) == 100 and first['changed_since']
    held = json.loads(rig.cache.read_text())
    rig.wf.calls.clear()
    # These counters remain below the unchanged program at version 100: no scalar maximum works.
    moved = rig.cores[0:3]
    rig.bump(*moved)
    second = rig.listing(first['changed_since'])
    assert rig.wf.calls == [f'[ap:{core}]' for core in moved]
    assert len(second['programs']) == 100 and second['changed_since'] != first['changed_since']
    assert len(rig.engine_reads) == 2
    current = json.loads(rig.cache.read_text())
    assert current[rig.cores[-1]] == held[rig.cores[-1]]
    for core in moved:
        assert current[core]['version'] == held[core]['version'] + 1


def test_full_scan_at_start_and_daily_but_unreadable_room_never_falls_back(rig, monkeypatch):
    pane = SealScan(runner=rig.child, clock=lambda: rig.now[0])
    first = pane.run_once()
    assert first['error'] is None and len(rig.wf.calls) == 100
    assert '--root-cache' in rig.child_calls[0] and '--changed-since' not in rig.child_calls[0]
    rig.wf.calls.clear()
    rig.now[0] += 1800
    pane.run_once()
    assert rig.wf.calls == [] and '--changed-since' in rig.child_calls[-1]
    rig.now[0] = 100_000 + 86400
    pane.run_once()
    assert len(rig.wf.calls) == 100 and '--changed-since' not in rig.child_calls[-1]
    rig.wf.calls.clear()
    rig.now[0] += 1800

    def unavailable(path=None):
        raise OSError('The fixture Program Core cannot be read')

    with monkeypatch.context() as patch:
        patch.setattr(Store, 'reader', unavailable)
        answer = pane.run_once()
        assert answer['error'] and rig.wf.calls == []
        assert rig.child_answers[-1]['ok'] is False and rig.child_answers[-1]['programs'] is None
        rig.wf.calls.clear()
        pane.run_once()
        assert '--changed-since' in rig.child_calls[-1] and rig.wf.calls == []
    rig.wf.calls.clear()
    # A new App instance never trusts a file left by an earlier App instance as its initial scan.
    SealScan(runner=rig.child, clock=lambda: rig.now[0]).run_once()
    assert '--changed-since' not in rig.child_calls[-1] and len(rig.wf.calls) == 100


def test_unchanged_program_rejudged_on_the_clock(rig, monkeypatch):
    """A clock-sensitive rule double changes its answer; only the root read may be reused."""
    calls = []

    def timed_word(parsed, card, live, error=None, *, pause=None):
        calls.append((rig.now[0], card['title']))
        return status.FINISHED if rig.now[0] < 100_100 else status.HALTED

    monkeypatch.setattr(status, 'status_word', timed_word)
    first = rig.listing()
    assert all(row['finished'] for row in first['programs'])
    rig.wf.calls.clear()
    rig.now[0] += 1800
    second = rig.listing(first['changed_since'])
    assert rig.wf.calls == [] and len(calls) == 200
    assert calls[-1][0] == rig.now[0]
    assert all(row['status'] == status.HALTED and not row['finished'] and row['as_of'] == rig.now[0]
               for row in second['programs'])


def test_local_stores_reread_every_scan(rig):
    first = rig.listing()
    core = rig.cores[0]
    rig.cards[core]['result'] = {'state': 'halted', 'at': 2}
    rig.cards[core]['owed'] = {'items': ['A remaining result']}
    rig.latest[core] = {'state': 'reopened', 'sealed_at': 2}
    rig.stars[core] = 7
    rig.wf.calls.clear()
    second = rig.listing(first['changed_since'])
    row = next(row for row in second['programs'] if row['core'] == core)
    assert rig.wf.calls == []
    assert (row['status'], row['accepts'], row['reopened'], row['session_stars'], row['owed']) == (
        status.HALTED, False, True, 7, ['A remaining result'])
    # Room projects each program's canonical lifecycle; the presentation scan also reads the ledger once.
    assert rig.local_reads == {'cards': [rig.cores, rig.cores], 'latest': 2 * (len(rig.cores) + 1),
                               'stars': [rig.cores, rig.cores]}
    rig.sealed[core] = {'state': 'sealed', 'outcome': 'completed', 'sealed_at': 3}
    rig.latest[core] = rig.sealed[core]
    third = rig.listing(second['changed_since'])
    assert core not in {row['core'] for row in third['programs']} and rig.wf.calls == []
    assert core not in json.loads(rig.cache.read_text())


def test_root_cache_is_the_childs_file(rig, monkeypatch):
    pane = SealScan(runner=rig.child, clock=lambda: rig.now[0])
    original_open = Path.open
    original_replace = __import__('os').replace
    replacements = []

    def child_open(path, *args, **kwargs):
        if path == rig.cache:
            assert rig.in_child[0], 'The pane must not read or write its child-owned root cache'
        return original_open(path, *args, **kwargs)

    def replaced(source, target):
        if Path(target) == rig.cache:
            assert rig.in_child[0] and Path(source).parent == rig.cache.parent and Path(source) != rig.cache
            replacements.append((str(source), str(target)))
        return original_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', child_open)
        patch.setattr(__import__('os'), 'replace', replaced)
        answer = pane.run_once()
        assert answer['error'] is None
        first_mark = rig.child_answers[-1]['changed_since']
        rig.now[0] += 1800
        pane.run_once()
    assert len(replacements) == 2
    assert rig.child_calls[0][rig.child_calls[0].index('--root-cache') + 1] == str(rig.cache)
    assert rig.child_calls[1][rig.child_calls[1].index('--changed-since') + 1] == first_mark
    data = json.loads(rig.cache.read_text())
    assert set(data) == set(rig.cores)
    for core, entry in data.items():
        assert set(entry) == {'version', 'root', 'read_at'}
        assert entry['root']['note'] == ROOT_NOTE and entry['read_at'] == 100_000
        assert entry['root']['id'] == f'root-{core}'
    # The final status rows are carried, not the cached notes or a second copy of the root cache.
    assert ROOT_NOTE not in json.dumps(pane.__dict__, default=str)
    assert 'changed_since' not in pane.status() and 'root_cache' not in pane.status()
    assert not list(rig.cache.parent.glob('*.tmp'))


@pytest.mark.parametrize('damage', ['absent', 'invalid JSON', 'invalid entry', 'unreadable'])
def test_unreadable_root_cache_is_a_full_scan(rig, monkeypatch, damage):
    first = rig.listing()
    rig.wf.calls.clear()
    if damage == 'absent':
        rig.cache.unlink()
    elif damage == 'invalid JSON':
        rig.cache.write_text('{broken')
    elif damage == 'invalid entry':
        rig.cache.write_text(json.dumps({rig.cores[0]: {'version': 1, 'root': None, 'read_at': 1}}))
    original_open = Path.open

    def unreadable(path, mode='r', *args, **kwargs):
        if path == rig.cache and damage == 'unreadable' and mode == 'r':
            raise PermissionError('The fixture root cache is unreadable')
        return original_open(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', unreadable)
        second = rig.listing(first['changed_since'])
    assert second['ok'] and len(rig.wf.calls) == 100 and len(second['programs']) == 100
    assert set(json.loads(rig.cache.read_text())) == set(rig.cores)


def test_unindexed_program_is_not_rediscovered_and_missing_cache_entry_is_read(rig):
    first = rig.listing()
    unindexed, missing = rig.cores[:2]
    with rig.store.write('meta') as tx:
        tx.execute('DELETE FROM meta_programs WHERE core=?', (unindexed,))
    data = json.loads(rig.cache.read_text())
    del data[missing]
    rig.cache.write_text(json.dumps(data))
    rig.wf.calls.clear()
    second = rig.listing(first['changed_since'])
    assert rig.wf.calls == [f'[ap:{missing}]']
    assert unindexed not in {row['core'] for row in second['programs']}
    rig.wf.calls.clear()
    rig.listing(second['changed_since'])
    assert rig.wf.calls == []


def test_full_scan_rewrites_the_file_whole(rig):
    first = rig.listing()
    data = json.loads(rig.cache.read_text())
    data['GHOST1'] = deepcopy(data[rig.cores[0]])
    rig.cache.write_text(json.dumps(data))
    rig.wf.calls.clear()
    second = rig.listing()
    assert first['ok'] and second['ok'] and len(rig.wf.calls) == 100
    assert set(json.loads(rig.cache.read_text())) == set(rig.cores)


def test_without_revision_flags_keeps_the_envelope_but_still_reads_room_inventory(rig):
    answer = asyncio.run(status.unsealed(rig.wf))
    assert set(answer) == {'schema', 'action', 'ok', 'as_of', 'programs', 'warnings'}
    assert len(rig.wf.calls) == 100 and not rig.cache.exists()
    assert len(rig.engine_reads) == 1
    out = io.StringIO()
    args = oc_seal.parser().parse_args(['--unsealed', '--json'])
    assert asyncio.run(oc_seal.run_unsealed(args, out)) == 0
    assert set(json.loads(out.getvalue())) == set(answer)


def test_failed_child_keeps_the_mark_and_the_last_answer(rig):
    pane = SealScan(runner=rig.child, clock=lambda: rig.now[0])
    first = pane.run_once()
    mark = rig.child_answers[-1]['changed_since']
    pane.runner = lambda argv, deadline: (1, 'No JSON answer', 'A fixture failure')
    rig.now[0] += 1800
    failed = pane.run_once()
    assert failed['programs'] == first['programs'] and failed['error']
    pane.runner = rig.child
    rig.now[0] += 1800
    pane.run_once()
    assert rig.child_calls[-1][rig.child_calls[-1].index('--changed-since') + 1] == mark


@pytest.mark.parametrize('mark', ['not a MARK', 'bnVsbA==', 'eyJQMDAwMDAiOm51bGx9'])
def test_unreadable_mark_is_a_full_scan_not_an_error(rig, mark):
    rig.listing()
    rig.wf.calls.clear()
    answer = rig.listing(mark)
    assert answer['ok'] and answer['changed_since'] and len(rig.wf.calls) == 100


def test_a_program_absent_from_the_mark_is_read(rig):
    import base64

    first = rig.listing()
    marked = json.loads(base64.urlsafe_b64decode(first['changed_since']))
    del marked[rig.cores[0]]
    mark = base64.urlsafe_b64encode(json.dumps(marked).encode()).decode()
    rig.wf.calls.clear()
    rig.listing(mark)
    assert rig.wf.calls == [f'[ap:{rig.cores[0]}]']


def test_failed_root_read_is_not_a_kept_root(rig, monkeypatch):
    first = rig.listing()
    core = rig.cores[0]
    rig.bump(core)
    read_root = status.read_root

    async def failed(wf, handle):
        if handle == f'[ap:{core}]':
            return {'error': 'transient', 'detail': 'A fixture read failed', 'archived': None}
        return await read_root(wf, handle)

    with monkeypatch.context() as patch:
        patch.setattr(status, 'read_root', failed)
        second = rig.listing(first['changed_since'])
    assert second['programs'][0]['error'] == 'transient'
    assert core not in json.loads(rig.cache.read_text())
    rig.wf.calls.clear()
    third = rig.listing(second['changed_since'])
    assert rig.wf.calls == [f'[ap:{core}]'] and third['programs'][0]['error'] is None
