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


@pytest.fixture
def env(tmp_path, monkeypatch):
    path = tmp_path / 'private' / 'pins.json'
    pins, cards = SessionPins(path, clock=lambda: 100), ProgramCards(path, clock=lambda: 200)
    monkeypatch.setattr(cli, 'SessionPins', lambda: pins)
    monkeypatch.setattr(cli, 'ProgramCards', lambda: cards)
    monkeypatch.setattr(cli.oc_seal_ledger, 'read', lambda: {})
    def down(): raise OSError('pane down/route missing')
    monkeypatch.setattr(cli, 'pane_cards', down)
    async def running(**kwargs):
        assert kwargs == {'no_workflowy': True, 'verify_programs': False}
        print('RUNNING · 1 active sessions\nProgram [ap:RUN001] · Working (metadata)')
        return 0
    monkeypatch.setattr(oc_running, 'run_running', running)
    e = SimpleNamespace(pins=pins, cards=cards)
    def seed(core, *, state=None, owed=None):
        pins.set('program:' + core)
        parts = replace_parts({}, by='test', at=1, purpose='Why ' + core)
        if state:
            parts = replace_parts(parts, by='test', at=2, result='What came out', state=state, owed=owed)
        card = {'schemaVersion': 1, 'core': core, 'root': f'[ap:{core}]', 'title': 'Program ' + core,
                'card': 'card-uuid', 'kind': 'full', **parts, 'resumed_at': None,
                'workflowy_modified': 3, 'written_at': 4, 'state_seen': None}
        with cards._locked(core): cards._save(card)
        return card
    e.seed = seed
    return e


def rows(data):
    return {row['core']: row for g in data['groups'] for row in g['programs']}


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
