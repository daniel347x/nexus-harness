"""Seal-ledger integration: only after capture, never a reason to undo a seal."""
import argparse
import asyncio
import json
import time
from types import SimpleNamespace

import pytest

import oc_seal


@pytest.fixture
def seal_env(tmp_path, monkeypatch):
    path = tmp_path / 'state' / 'seals.jsonl'
    config = tmp_path / 'settings.json'
    config.write_text(json.dumps({'seal_ledger_path': str(path)}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    calls = []
    state = {'seal': None, 'clear': True, 'capture_ok': True, 'pointer_ok': True}

    async def root(program):
        return 'A program', 'seal: null\n', {'seal': state['seal']}, []

    async def capture(program, note):
        calls.append('capture')
        assert not path.exists()
        return state['capture_ok'], '[ap:SEALED]', 'capture detail'

    async def pointer(program, note, handle):
        calls.append('pointer')
        if not state['pointer_ok']:
            raise SystemExit('pointer failed')
        return 'pointer set'

    monkeypatch.setattr(oc_seal, 'load_config', lambda: {})
    monkeypatch.setattr(oc_seal, 'session_number', lambda args: '(Manager-Session 222)')
    monkeypatch.setattr(oc_seal, 'read_root', root)
    monkeypatch.setattr(oc_seal, 'quiescence', lambda *args: (state['clear'], [], []))
    monkeypatch.setattr(oc_seal, 'capture_seal', capture)
    monkeypatch.setattr(oc_seal, 'point_pointer', pointer)
    args = argparse.Namespace(program='[ap:5CKYAT]', session=None, account=None, authority='Dan: seal it',
                              outcome='completed', evidence=[], dry_run=False, board=None)
    return SimpleNamespace(path=path, calls=calls, state=state, args=args)


def test_seal_appends_after_capture_before_pointer(seal_env, monkeypatch):
    env = seal_env

    async def pointer(*args):
        env.calls.append('pointer')
        assert env.path.exists(), 'successful capture must append the seal ledger before the root pointer'
        assert json.loads(env.path.read_text())['seal'] == '[ap:SEALED]'
        return 'pointer set'

    monkeypatch.setattr(oc_seal, 'point_pointer', pointer)
    monkeypatch.setattr(time, 'time', lambda: 123.456)
    assert asyncio.run(oc_seal.run(env.args)) == 0
    assert env.calls == ['capture', 'pointer']
    assert [json.loads(line) for line in env.path.read_text().splitlines()] == [
        {'core': '5CKYAT', 'sealed_at': 123456, 'seal': '[ap:SEALED]', 'by': 'oc_seal', 'at': 123456}]


def test_dry_run_writes_no_ledger(seal_env):
    env = seal_env
    env.args.dry_run = True
    assert asyncio.run(oc_seal.run(env.args)) == 0
    assert not env.path.exists() and env.calls == []


def test_quiescence_refusal_writes_no_ledger(seal_env):
    env = seal_env
    env.state['clear'] = False
    assert asyncio.run(oc_seal.run(env.args)) == 1
    assert not env.path.exists() and env.calls == []


def test_already_sealed_refusal_writes_no_ledger(seal_env):
    env = seal_env
    env.state['seal'] = '[ap:OLDSEA]'
    with pytest.raises(SystemExit, match='already carries seal'):
        asyncio.run(oc_seal.run(env.args))
    assert not env.path.exists() and env.calls == []


def test_failed_capture_writes_no_ledger(seal_env):
    env = seal_env
    env.state['capture_ok'] = False
    assert asyncio.run(oc_seal.run(env.args)) == 1
    assert not env.path.exists() and env.calls == ['capture']


def test_append_failure_is_one_printed_line_and_seal_still_completes(seal_env, monkeypatch, capsys):
    env = seal_env
    attempts = []

    def failed_append(*args):
        attempts.append(args)
        raise OSError('disk full\nwrite unavailable')

    monkeypatch.setattr(oc_seal, 'oc_seal_ledger', SimpleNamespace(append=failed_append), raising=False)
    assert asyncio.run(oc_seal.run(env.args)) == 0
    output = capsys.readouterr().out
    assert len(attempts) == 1 and env.calls == ['capture', 'pointer']
    assert [line for line in output.splitlines() if 'seal ledger append failed' in line] == [
        '⚠️ seal ledger append failed: disk full write unavailable; the seal stands.']
    assert 'SEALED · [ap:5CKYAT]' in output and not env.path.exists()


def test_pointer_failure_keeps_the_already_appended_line(seal_env):
    env = seal_env
    env.state['pointer_ok'] = False
    assert asyncio.run(oc_seal.run(env.args)) == 1
    assert env.calls == ['capture', 'pointer']
    assert json.loads(env.path.read_text())['core'] == '5CKYAT'
