"""The CLI uses A's real owner with an in-memory Workflowy and private store."""
import asyncio
import json

import pytest

import oc_card as cli
from test_program_cards import Workflowy, ROOT, record, store, quick_note


@pytest.fixture
def env(monkeypatch, tmp_path):
    wf, cards = Workflowy(), store(tmp_path)

    class Context:
        async def __aenter__(self):
            return wf

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr(cli, 'WorkflowyHTTP', Context)
    monkeypatch.setattr(cli, 'ProgramCards', lambda: cards)
    return wf, cards


def test_birth_then_revision_and_show(env, capsys):
    wf, cards = env
    assert cli.main([ROOT, '--purpose', 'Why Dan wants it.', '--by', 'forklift']) == 0
    assert cli.main([ROOT, '--purpose', 'Changed purpose.', '--by', 'Conductor', '--why', 'discovery', '--show']) == 0
    out = capsys.readouterr().out
    assert 'rev 2 · discovery' in out and 'Changed purpose.' in out
    assert len(wf.children) == 1 and cards.load(ROOT)['purpose']['rev'] == 2


def test_quick_halt_infers_state_and_question(env, capsys):
    wf, cards = env
    cli.main([ROOT, '--purpose', 'Purpose'])
    wf.root['note'] = quick_note('halted', 'Which way?')
    assert cli.main([ROOT, '--result', 'Waiting for a choice.', '--json']) == 0
    card = cards.load(ROOT)
    assert card['result']['state'] == 'halted'
    assert card['owed']['items'] == ['Dan: answer — Which way?']


def test_full_state_and_owed_only(env):
    wf, cards = env
    wf.root['note'] = ''
    assert cli.main([ROOT, '--purpose', 'Purpose', '--owed', 'Dan: try it']) == 0
    assert cli.main([ROOT, '--result', 'Landed', '--done', '--owed', 'none']) == 0
    assert cli.main([ROOT, '--owed', 'Manager: remind Dan']) == 0
    assert cards.load(ROOT)['owed']['items'] == ['Manager: remind Dan']


def test_open_heals_and_json_is_contract(env, capsys):
    wf, cards = env
    wf.children = [record()]
    assert cli.main([ROOT, '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['source'] == 'fresh' and result['schemaVersion'] == 1
    assert not any(v in ('edit', 'point.capture') for _, v, _ in wf.calls)


def test_failed_open_retains_local(env, capsys):
    wf, cards = env
    cli.main([ROOT, '--purpose', 'Saved purpose'])
    wf.fail = ('node', 'scry')
    assert cli.main([ROOT, '--show']) == 0
    assert 'Saved purpose' in capsys.readouterr().out


def test_daemon_connection_failure_still_opens_local_card(env, monkeypatch, capsys):
    cli.main([ROOT, '--purpose', 'Saved purpose'])
    class Down:
        async def __aenter__(self): raise OSError('daemon down')
        async def __aexit__(self, *args): pass
    monkeypatch.setattr(cli, 'WorkflowyHTTP', Down)
    assert cli.main([ROOT, '--show']) == 0
    assert 'Saved purpose' in capsys.readouterr().out


@pytest.mark.parametrize('args', [
    ['--purpose', 'x' * 1401], ['--purpose', ''], ['--purpose', 'ok', '--owed', 'not an owner'],
    ['--done'], ['--result', 'No full state'],
])
def test_invalid_write_never_mutates(env, args):
    wf, cards = env
    wf.root['note'] = ''
    assert cli.main([ROOT, *args]) == 1
    assert not wf.children and cards.load(ROOT) is None


def test_workflowy_failure_never_publishes(env):
    wf, cards = env
    wf.fail = ('anchor', 'point.capture')
    assert cli.main([ROOT, '--purpose', 'Purpose']) == 1
    assert cards.load(ROOT) is None


def test_birth_failure_prints_exact_repair_and_does_not_raise(env, capsys):
    import shlex
    wf, cards = env
    wf.fail = ('anchor', 'point.capture')
    assert asyncio.run(cli.write_birth(wf, ROOT, purpose="Dan's purpose", owed=['Dan: inspect'], by='forklift', kind='quick')) is None
    command = capsys.readouterr().out.split('Repair: ', 1)[1].strip()
    assert shlex.split(command) == ['oc.sh', 'card', ROOT, '--purpose', "Dan's purpose", '--by', 'forklift', '--owed', 'Dan: inspect']
    assert cards.load(ROOT) is None


def test_birth_validation_reuses_part_limits(env):
    assert cli.validate_birth('Purpose', ['Dan: try it'])['owed']['items'] == ['Dan: try it']
    with pytest.raises(ValueError, match='--purpose'):
        cli.validate_birth(None)
    with pytest.raises(ValueError, match='maximum 1400'):
        cli.validate_birth('x' * 1401)
    with pytest.raises(ValueError, match='maximum 1400'):
        cli.validate_birth('Purpose', ['Dan: ' + 'x' * 1400])


def test_default_writer_uses_the_existing_caller_owner(monkeypatch):
    import oc_launch
    monkeypatch.delenv('OC_CARD_BY', raising=False)
    monkeypatch.setattr(oc_launch, 'launched_by', lambda: 'cc-real-caller')
    assert cli.parser().parse_args([ROOT]).by == 'cc-real-caller'
    monkeypatch.setenv('OC_CARD_BY', 'Conductor -001')
    assert cli.parser().parse_args([ROOT]).by == 'Conductor -001'


def test_only_current_halt_is_resumed_on_steer(env):
    wf, cards = env
    cli.main([ROOT, '--purpose', 'Purpose'])
    assert cli.resume_card(ROOT, halted_only=True) is None
    wf.root['note'] = quick_note('halted', 'Choose?')
    cli.main([ROOT, '--result', 'Waiting'])
    cards.clock = lambda: cards.load(ROOT)['result']['at'] + 1
    resumed = cli.resume_card(ROOT, halted_only=True)
    assert resumed['resumed_at'] >= resumed['result']['at']
    assert cli.resume_card(ROOT, halted_only=True) is None
