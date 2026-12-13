"""Offline CLI/API parity; all stores are temporary, all observers fake."""
import asyncio
import io
import json
from types import SimpleNamespace

import pytest

import oc_running
import oc_starred as cli
from oc_pins import SessionPins
from program_cards import ProgramCards, replace_parts, GROUPS


def seed_mark_store(when=0.0):
    """This test's own migrated engine mark store (W5-A): the stars and keeps these readers now
    answer from. Fixture admission records migrated_at through the engine's own test hook;
    production still admits only the one-time import."""
    from engine.mark import MarkStore, schema
    from engine.store import Store
    with Store.open() as store:
        schema.ensure(store)
        return MarkStore(store, clock=lambda: when).mark_migrated_for_test(ts=when)


@pytest.fixture
def env(tmp_path, monkeypatch):
    seed_mark_store()
    pins = SessionPins(clock=lambda: 100)
    cards = ProgramCards(tmp_path / 'library' / 'app-marks' / 'program-cards', tmp_path / 'locks' / 'program-cards',
                         clock=lambda: 200)
    monkeypatch.setattr(cli, 'SessionPins', lambda: pins)
    monkeypatch.setattr(cli, 'ProgramCards', lambda: cards)
    monkeypatch.setattr(cli.oc_seal_ledger, 'read', lambda: {})
    def down(): raise OSError('pane down/route missing')
    monkeypatch.setattr(cli, 'pane_cards', down)
    async def running_env(**kwargs):
        assert kwargs == {'no_workflowy': True, 'verify_programs': False}
        return {'status': 'ok', 'sessions': [{'sid': 'ses_1', 'program': '[ap:RUN001]'}]}
    monkeypatch.setattr(oc_running, 'running_envelope', running_env)
    e = SimpleNamespace(pins=pins, cards=cards)
    def seed(core, *, state=None, owed=None):
        pins.set('program:' + core)
        parts = replace_parts({}, by='test', at=1, purpose='Why ' + core)
        if state:
            parts = replace_parts(parts, by='test', at=2, result='What came out', state=state, owed=owed,
                                  no_report='a test fixture' if state == 'done' else None)
        card = {'schemaVersion': 1, 'core': core, 'root': f'[ap:{core}]', 'title': 'Program ' + core,
                'card': 'card-uuid', 'kind': 'full', **parts, 'resumed_at': None,
                'workflowy_modified': 3, 'written_at': 4, 'state_seen': None}
        with cards._locked(core): cards._save(card)
        return card
    e.seed = seed
    return e


def rows(data):
    return {row['core']: row for g in data['groups'] for row in g['programs']}


def test_running_result_is_current_progress_even_when_not_live(env, capsys):
    env.seed('PROG01', state='running')
    env.seed('OWED01', state='running', owed='Dan: review the pause')
    assert cli.main(['--json']) == 0
    found = rows(json.loads(capsys.readouterr().out))
    assert (found['PROG01']['group'], found['PROG01']['reason'], found['PROG01']['live']) == (
        'running', 'running', False)
    assert (found['OWED01']['group'], found['OWED01']['reason']) == ('needs_you', 'owed')


def test_fallback_uses_shared_rule_including_tucked_stars(env, capsys):
    env.seed('RUN001')
    env.seed('DONE01', state='done', owed='none')
    env.seed('HALT01', state='halted', owed='Dan: choose the route')
    env.pins.set('program:NOCARD')
    assert cli.main(['--json']) == 0
    found = rows(json.loads(capsys.readouterr().out))
    assert {core: row['group'] for core, row in found.items()} == {
        'RUN001': 'running', 'DONE01': 'forgettable', 'HALT01': 'needs_you', 'NOCARD': 'unjudged'}
    assert found['RUN001']['live'] is True and found['DONE01']['live'] is False


def test_fallback_partial_running_envelope_marks_unlisted_unknown(env, monkeypatch, capsys):
    async def partial(**kwargs):
        return {'status': 'partial', 'sessions': [{'sid': 'ses_1', 'program': '[ap:RUN001]'}]}
    monkeypatch.setattr(oc_running, 'running_envelope', partial)
    env.seed('RUN001')
    env.seed('DONE01', state='done', owed='none')
    assert cli.main(['--json']) == 0
    found = rows(json.loads(capsys.readouterr().out))
    assert found['RUN001']['live'] is True and found['DONE01']['live'] is None


def test_pane_first_preserves_its_envelope_and_never_calls_fallback(env, monkeypatch, capsys):
    data = {'schemaVersion': 1, 'as_of': 123, 'groups': [{'key': key, 'programs': []} for key in GROUPS]}
    monkeypatch.setattr(cli.urllib.request, 'urlopen', lambda url, **kw: io.BytesIO(json.dumps(data).encode()))
    monkeypatch.setattr(cli, 'pane_cards', PANE_CARDS)
    async def fail(*args): pytest.fail('fallback entered while pane answered')
    monkeypatch.setattr(cli, 'fallback_cards', fail)
    assert cli.main(['--json']) == 0
    assert json.loads(capsys.readouterr().out) == data


PANE_CARDS = cli.pane_cards


def test_keep_unkeep_and_clear_need_no_confirmation_and_preserve_timestamp(env, capsys):
    env.seed('DONE01', state='done', owed='none')
    assert cli.main(['--keep', 'DONE01', '--json']) == 0
    assert rows(json.loads(capsys.readouterr().out))['DONE01']['reason'] == 'kept'
    assert env.pins.get('program:DONE01')['pinned_at'] == 100
    assert cli.main(['--unkeep', '[ap:DONE01]', '--clear', '--json']) == 0
    data = json.loads(capsys.readouterr().out)
    assert data['cleared'] == [{'core': 'DONE01', 'pinned_at': 100}]
    assert env.pins.all() == {}
    env.pins.clock = lambda: 999
    env.pins.set('program:DONE01')
    assert env.pins.get('program:DONE01') == {'pinned_at': 100}  # Unkeep before Clear stays unkept.


@pytest.mark.parametrize('action', ['unstar', 'clear', 'undo'])
def test_fallback_original_chronology_survives_removal_and_reinsertion(env, capsys, action):
    # Deliberately not JSON insertion order; equal clocks have a stable key tie-break.
    for core, at in [('CCCCCC', 30), ('BBBBBB', 10), ('AAAAAA', 10)]:
        env.pins.clock = lambda at=at: at
        env.seed(core, state='done', owed='none')

    def ordered():
        assert cli.main(['--json']) == 0
        return [r['core'] for g in json.loads(capsys.readouterr().out)['groups'] for r in g['programs']]

    expected = ['AAAAAA', 'BBBBBB', 'CCCCCC']
    assert ordered() == expected
    original = env.pins.all()
    for core in expected:
        key = 'program:' + core
        if action == 'unstar':
            env.pins.set(key, False)
        else:
            assert cli.main(['--clear', core, '--json']) == 0
            assert json.loads(capsys.readouterr().out)['cleared'] == [
                {'core': core, 'pinned_at': original[key]['pinned_at']}]
        assert ordered() == [c for c in expected if c != core]
        if action == 'undo':
            env.pins.restore({key: original[key]})
        else:
            SessionPins(clock=lambda: 9999).set(key)
        assert ordered() == expected


def test_cli_clear_keeps_full_metadata_and_off_keep_cannot_edit_it(env, capsys):
    env.seed('DONE01', state='done', owed='none')
    env.pins.mark('program:DONE01', 'keep')
    # The whole entry (pinned_at and mark) is part of the CLI receipt too (U16): it is the Undo evidence.
    entry = env.pins.remove_many(['program:DONE01'])['program:DONE01']
    env.pins.restore({'program:DONE01': entry})
    card_bytes = (env.cards.folder / 'DONE01.json').read_bytes()
    assert cli.main(['--clear', 'DONE01', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['cleared'] == [{'core': 'DONE01', **entry}]
    assert cli.main(['--unkeep', 'DONE01', '--json']) == 0
    reply = capsys.readouterr()
    assert 'is not starred; mark unchanged' in reply.err
    assert rows(json.loads(reply.out)) == {}
    SessionPins(clock=lambda: 999).set('program:DONE01')
    assert env.pins.get('program:DONE01') == entry
    assert cli.main(['--json']) == 0
    assert rows(json.loads(capsys.readouterr().out))['DONE01']['reason'] == 'kept'
    assert (env.cards.folder / 'DONE01.json').read_bytes() == card_bytes


def test_cli_clear_reports_the_whole_entry_for_an_exact_undo(env, capsys):
    env.seed('DONE01', state='done', owed='none')
    env.pins.mark('program:DONE01', 'keep')
    removed = env.pins.remove_many(['program:DONE01'])
    env.pins.restore(removed)
    original = env.pins.all()
    assert cli.main(['--clear', 'DONE01', '--json']) == 0
    cleared = json.loads(capsys.readouterr().out)['cleared']
    assert cleared == [{'core': 'DONE01', **original['program:DONE01']}]
    assert cleared[0]['mark'] == 'keep'
    env.pins.restore({('program:' + row['core']): {k: v for k, v in row.items() if k != 'core'} for row in cleared})
    assert env.pins.all() == original  # the receipt alone restores the exact entry


def test_cli_multi_core_keep_reports_each_core_independently(env, capsys):
    env.seed('KEPT01', state='done', owed='none')
    assert cli.main(['--keep', 'KEPT01', 'GONE01', '--json']) == 0
    reply = capsys.readouterr()
    assert 'GONE01 is not starred; mark unchanged' in reply.err and 'KEPT01' not in reply.err
    assert env.pins.get('program:KEPT01')['mark'] == 'keep'  # GONE01's miss changed nothing elsewhere
    assert cli.main(['--unkeep', 'KEPT01', '--json']) == 0
    assert 'mark' not in env.pins.get('program:KEPT01')  # independent per-core results, never one invented whole-command claim


def test_clear_only_forgettable_by_default_explicit_core_can_clear_needs_you(env, capsys):
    env.seed('DONE01', state='done', owed='none')
    env.seed('HALT01', state='halted')
    env.pins.set('session:opencode:ses_test')
    assert cli.main(['--clear']) == 0
    assert 'Cleared DONE01 · pinned_at 100' in capsys.readouterr().out
    assert set(env.pins.all()) == {'program:HALT01', 'session:opencode:ses_test'}
    assert cli.main(['--clear', 'HALT01']) == 0
    assert set(env.pins.all()) == {'session:opencode:ses_test'}


def test_missing_keep_does_not_invent_a_star(env):
    assert cli.main(['--keep', 'ABSENT', '--json']) == 0
    assert env.pins.all() == {}


def test_no_quiet_timestamp_is_invented_and_seal_is_read_from_owner(env, monkeypatch, capsys):
    env.seed('QUIET1')
    env.pins.set('program:SEALED')
    monkeypatch.setattr(cli.oc_seal_ledger, 'read', lambda: {'SEALED': {'sealed_at': 1}})
    assert cli.main(['--json']) == 0
    found = rows(json.loads(capsys.readouterr().out))
    assert found['QUIET1']['group'] == 'running'  # old text is not proof of death
    assert found['SEALED']['group'] == 'forgettable'


def test_stopped_seal_is_forgettable_through_the_ledger_outcome_helper(env, monkeypatch, capsys):
    env.pins.set('program:STOPPD')
    monkeypatch.setattr(cli.oc_seal_ledger, 'read', lambda: {'STOPPD': {'sealed_at': 1, 'outcome': 'stopped'}})
    assert cli.main(['--json']) == 0
    found = rows(json.loads(capsys.readouterr().out))['STOPPD']
    assert (found['group'], found['reason'], found['sealed'], found['seal_outcome']) == (
        'forgettable', 'sealed · stopped', True, 'stopped')


def test_u03_a_paused_star_sits_in_paused_and_clear_leaves_it(env, monkeypatch, capsys):
    """U03 §5.5 through the fallback and the real Meta: a starred program Program Core's index reads paused is in the
    Paused group (title 'Paused' in the text), and --clear with no cores clears only forgettable, so its star stays
    while a done star goes; a halted star is still Needs you."""
    import oc_meta
    import program_cards
    from test_engine_meta import C1, PAUSED, QUICK_NOTE, card as meta_card, meta_indexed, pause_block
    paused, P = 'PAUS01', '[ap:PAUS01]'
    meta = meta_indexed(roots={P: {"name": f"{P} Demo #prog", "note": QUICK_NOTE + pause_block()}},
                        claude=[meta_card(C1, program=P, title=f"{P}-001 · Demo", created=PAUSED - 3600)])
    assert [(c.handle, c.status) for c in meta.overview().programs] == [(P, 'paused')]
    monkeypatch.setattr(oc_meta, 'open_meta', lambda **_: meta)
    env.seed(paused, state='halted', owed='Dan: choose the route')
    env.seed('DONE01', state='done', owed='none')
    env.seed('HALT01', state='halted')
    assert cli.main(['--json']) == 0
    data = json.loads(capsys.readouterr().out)
    groups = {g['key']: [row['core'] for row in g['programs']] for g in data['groups']}
    assert groups['paused'] == [paused] and groups['needs_you'] == ['HALT01'] and groups['forgettable'] == ['DONE01']
    found = rows(data)[paused]
    assert found['reason'].startswith('paused since ' + program_cards.since_day(PAUSED))
    assert cli.main([]) == 0
    text = capsys.readouterr().out
    assert '\nPaused\n' in text and f'[ap:{paused}] · Program {paused} · paused since ' in text
    assert cli.main(['--clear', '--json']) == 0
    cleared = json.loads(capsys.readouterr().out)
    assert [row['core'] for row in cleared['cleared']] == ['DONE01']
    assert set(env.pins.all()) == {f'program:{paused}', 'program:HALT01'}


def test_sync_is_uncapped_but_bounded_in_one_throwaway_process(env, monkeypatch):
    cores = [f'{n:06d}' for n in range(45)]
    calls = []
    def child(argv, **kwargs):
        calls.append((argv, kwargs))
        assert json.loads(argv[-1]) == cores
        return SimpleNamespace(stdout='[]')
    monkeypatch.setattr(cli.subprocess, 'run', child)
    assert asyncio.run(cli.sync_bounded(cores)) == []
    assert len(calls) == 1 and calls[0][1]['timeout'] == cli.SYNC_SECONDS + len(cores)
    def timeout(*a, **k): raise cli.subprocess.TimeoutExpired('sync', 15)
    monkeypatch.setattr(cli.subprocess, 'run', timeout)
    assert 'last usable local copies retained' in asyncio.run(cli.sync_bounded(cores))[0]


def test_sync_uses_store_owner_and_passes_every_star(env, monkeypatch):
    env.pins.set('program:ONE001')
    env.pins.set('program:TWO002')
    env.pins.set('session:opencode:ses_test')
    observed = []
    async def sync(cores): observed.extend(cores); return []
    monkeypatch.setattr(cli, 'sync_bounded', sync)
    assert cli.main(['--sync', '--json']) == 0
    assert observed == ['ONE001', 'TWO002']


def test_default_text_collapses_forgettable_and_all_shows_them(env, capsys):
    env.seed('HALT01', state='halted', owed='Dan: decide')
    env.seed('DONE01', state='done', owed='none')
    env.seed('DONE02', state='done', owed='none')
    assert cli.main([]) == 0
    text = capsys.readouterr().out
    assert '[ap:HALT01]' in text
    assert '+2 more finished · --all' in text
    assert '[ap:DONE01]' not in text and '[ap:DONE02]' not in text
    assert cli.main(['--all']) == 0
    full = capsys.readouterr().out
    assert '[ap:DONE01]' in full and '[ap:DONE02]' in full and '+2 more finished' not in full


def test_default_json_strips_app_extras_and_finished_bodies_unless_all(env, monkeypatch, capsys):
    payload = {
        'schemaVersion': 1, 'as_of': 123, 'revision': 'rev', 'nextAfter': 'X',
        'card_cores': ['HALT01', 'DONE01'], 'reports': {'HALT01': []}, 'seals': {'sealed': {'DONE01': {}}},
        'groups': [
            {'key': 'needs_you', 'programs': [
                {'core': 'HALT01', 'root': '[ap:HALT01]', 'title': 'Need', 'group': 'needs_you',
                 'reason': 'halted', 'purpose': {'text': 'keep me'}, 'result': {'text': 'r'}, 'owed': {'items': ['Dan: x']}},
            ]},
            {'key': 'running', 'programs': []},
            {'key': 'paused', 'programs': []},
            {'key': 'forgettable', 'programs': [
                {'core': 'DONE01', 'root': '[ap:DONE01]', 'title': 'Old', 'group': 'forgettable',
                 'reason': 'done', 'sealed': True, 'purpose': {'text': 'huge'}, 'progress': {'text': 'p'},
                 'result': {'text': 'huge'}, 'reports': [{'id': 'R1'}], 'owed': {'items': []}},
            ]},
            {'key': 'unjudged', 'programs': []},
        ],
    }
    monkeypatch.setattr(cli.urllib.request, 'urlopen', lambda url, **kw: io.BytesIO(json.dumps(payload).encode()))
    monkeypatch.setattr(cli, 'pane_cards', PANE_CARDS)
    assert cli.main(['--json']) == 0
    got = json.loads(capsys.readouterr().out)
    assert set(got) == {'schemaVersion', 'as_of', 'groups'}
    assert 'seals' not in got and 'reports' not in got and 'card_cores' not in got
    by_core = rows(got)
    assert by_core['HALT01']['purpose'] == {'text': 'keep me'}
    assert by_core['DONE01']['title'] == 'Old' and by_core['DONE01']['sealed'] is True
    assert not any(k in by_core['DONE01'] for k in ('purpose', 'progress', 'result', 'reports', 'owed'))
    assert cli.main(['--json', '--all']) == 0
    full = rows(json.loads(capsys.readouterr().out))
    assert full['DONE01']['purpose'] == {'text': 'huge'} and full['DONE01']['result'] == {'text': 'huge'}


def test_text_view_prints_typed_owed_items(monkeypatch, capsys):
    item = {'owed_id': 'o1', 'action_kind': 'review', 'text': 'review the pause', 'owners': ['dan'], 'state': 'open'}
    monkeypatch.setattr(cli, 'SessionPins', lambda: SimpleNamespace(all=lambda: {}, mark=lambda *a: True))
    async def inventory(stars):
        return {'groups': [{'key': key, 'programs': [{'core': 'OWED02', 'root': '[ap:OWED02]', 'title': 'Program OWED02',
                                                       'reason': 'owed', 'owed': {'items': [item]}}] if key == 'needs_you' else []}
                           for key in GROUPS]}
    monkeypatch.setattr(cli, 'inventory', inventory)
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    assert '  [ap:OWED02] · Program OWED02 · owed\n    Dan: review the pause\n' in out and 'owed_id' not in out
