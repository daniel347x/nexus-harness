"""The CLI uses A's real owner with an in-memory Workflowy and private store."""
import asyncio
import json

import pytest

import oc_card as cli
import program_cards
from test_program_cards import Workflowy, ROOT, record, store, quick_note
from test_workflowy_invocation import adapter, Peer, serving  # noqa: F401 — parametrized real adapters


@pytest.fixture(autouse=True)
def done_rule_off(monkeypatch):
    """The done rule is tested on its own below, both ways; the other tests pin it off, so the release's one-line
    switch changes none of their expectations."""
    monkeypatch.setattr(program_cards, 'DONE_NEEDS_REPORT', False)


@pytest.fixture(autouse=True)
def migrated_prog_records(_private_engine_store):
    """Every card read or write here needs W4-B's cutover gate: this test's own engine store, schema applied, marked
    migrated. conftest's _private_engine_store already points OC_ENGINE_DIR at the test's folder and clears the live
    store; depending on it makes that certain before this fixture opens anything."""
    from engine.prog import ProgRecords, ensure
    from engine.store import Store
    with Store.open() as store:
        ensure(store)
        ProgRecords(store).mark_migrated(at=1_796_000_000.0)
    yield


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


def test_full_program_publishes_a_running_result(env, capsys):
    wf, cards = env
    wf.root['note'] = ''
    assert cli.main([ROOT, '--purpose', 'Purpose']) == 0
    capsys.readouterr()
    assert cli.main([ROOT, '--result', 'Still going.', '--running', '--by', 'Conductor -001', '--json']) == 0
    card = json.loads(capsys.readouterr().out)
    assert card['result']['state'] == 'running' and card['result']['text'] == 'Still going.'
    assert card['result']['by'] == 'Conductor -001' and card['owed']['items'] == []
    assert '· running' in wf.children[0]['note'] and 'Still going.' in wf.children[0]['note']
    assert cards.load(ROOT)['result']['state'] == 'running'


def test_progress_write_and_unchanged_output(env, capsys):
    wf, cards = env
    cards.clock = cli.time.time
    assert cli.main([ROOT, '--purpose', 'Purpose']) == 0
    capsys.readouterr()
    assert cli.main([ROOT, '--progress', '~40%', '--by', 'Conductor -001']) == 0
    assert '📇 Card updated' in capsys.readouterr().out
    wf.calls.clear()
    assert cli.main([ROOT, '--progress', '  ~40% \n', '--by', 'Conductor -002']) == 0
    assert '📇 Progress unchanged' in capsys.readouterr().out
    assert cards.load(ROOT)['progress']['by'] == 'Conductor -001'
    assert not any(v in ('edit', 'move', 'export', 'point.capture') for _, v, _ in wf.calls)
    assert cli.main([ROOT, '--show']) == 0
    assert '**Progress**' in capsys.readouterr().out


def test_progress_can_accompany_result(env, capsys):
    wf, cards = env
    assert cli.main([ROOT, '--purpose', 'Purpose']) == 0
    assert cli.main([ROOT, '--result', 'Still going.', '--running', '--progress', '~40%', '--json']) == 0
    assert cards.load(ROOT)['progress']['text'] == '~40%'
    assert cards.load(ROOT)['result']['text'] == 'Still going.'


@pytest.mark.parametrize('explicit', [None, '~99% · handed over',
                                      '100% · done — The local defect was fixed on both devices.'])
@pytest.mark.parametrize('quick', [False, True])
def test_done_cli_writes_automatic_progress_and_honors_same_call_progress(env, capsys, explicit, quick):
    wf, cards = env
    wf.root['note'] = quick_note('done') if quick else ''
    assert cli.main([ROOT, '--purpose', 'Purpose', '--progress', '~98%']) == 0
    capsys.readouterr()
    args = [ROOT, '--result', 'Delivered. Details follow.', '--by', 'Conductor -002', '--json']
    if not quick:
        args.append('--done')
    if explicit:
        args.extend(['--progress', explicit])
    assert cli.main(args) == 0
    card = json.loads(capsys.readouterr().out)
    assert card['progress'] == {'text': explicit or '100% · done — Delivered.',
                                'at': card['result']['at'], 'by': card['result']['by']}
    assert cards.load(ROOT, strict=True)['progress'] == card['progress']
    assert card['progress']['text'] in wf.children[0]['note']


def test_progress_without_a_card_fails_without_workflowy_write(env, capsys):
    wf, cards = env
    assert cli.main([ROOT, '--progress', '~40%']) == 1
    assert 'card: a new card needs Purpose' in capsys.readouterr().err
    assert cards.load(ROOT) is None and not wf.children
    assert not any(v in ('edit', 'move', 'export', 'point.capture') for _, v, _ in wf.calls)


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
    ['--done'], ['--result', 'No full state'], ['--running'],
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


def test_lost_capture_and_local_publish_recover_without_repeating_card_write(adapter, monkeypatch, tmp_path):
    backing, cards = Workflowy(), store(tmp_path)
    peer = Peer('lost', fault_on=('anchor', 'point.capture'))
    saves, original_save = [], cards._save

    def fail_publish_once(card):
        saves.append(card)
        if len(saves) == 1:
            raise OSError('local publication interrupted after Workflowy acknowledgement')
        return original_save(card)

    def read(request):
        family = request['params']['name']
        args = request['params']['arguments']
        params = {k: v for k, v in args['params'].items() if k != '_nexus'}
        return json.loads(asyncio.run(backing.call(family, args['verb'], params)))

    peer.reader = read
    monkeypatch.setattr(cards, '_save', fail_publish_once)
    monkeypatch.setattr(cli, 'ProgramCards', lambda: cards)
    with serving(peer) as url:
        monkeypatch.setattr(cli, 'WorkflowyHTTP', lambda: adapter(url))
        assert cli.main([ROOT, '--purpose', 'Restart-safe card', '--by', 'test']) == 0
    assert cards.load(ROOT)['purpose']['text'] == 'Restart-safe card'
    assert len(backing.children) == 1 and len(saves) == 2
    assert sum(verb == 'point.capture' for _, verb, _ in backing.calls) == 1
    assert len([e for e in peer.effects if e[:2] == ('anchor', 'point.capture')]) == 1


def test_local_projection_failure_retries_only_projection(env, monkeypatch):
    backing, cards = env
    original, saves = cards._save, []
    def interrupted_once(card):
        saves.append(card)
        if len(saves) == 1:
            raise OSError('Library publish lost')
        return original(card)
    monkeypatch.setattr(cards, '_save', interrupted_once)
    assert cli.main([ROOT, '--purpose', 'Already in Workflowy']) == 0
    assert len(saves) == 2
    assert sum(verb == 'point.capture' for _, verb, _ in backing.calls) == 1


def test_birth_unknown_prints_read_back_not_blind_write_repair(env, capsys):
    from workflowy_invocation import OutcomeUnknown, WorkflowyToolError
    wf, _ = env
    async def lost(*args, **kwargs):
        raise OutcomeUnknown('nxi1-test', 'receipt missing')
    wf.call = lost
    assert asyncio.run(cli.write_birth(wf, ROOT, purpose='Purpose')) is None
    out = capsys.readouterr().out
    assert 'upstream_outcome_unknown' in out and 'Read back' in out and 'Repair:' not in out

    # Typed invocation_key_conflict (via wrapped error) also instructs read-back without blind repair.
    async def conflict(*args, **kwargs):
        raise WorkflowyToolError('anchor.point.capture failed', error={'code': 'invocation_key_conflict', 'message': 'conflict'})
    wf.call = conflict
    assert asyncio.run(cli.write_birth(wf, ROOT, purpose='Purpose')) is None
    out = capsys.readouterr().out
    assert 'Read back' in out and 'Repair:' not in out

    # Prose-only error quoting the code name is NOT misclassified as unknown/conflict.
    async def prose_only(*args, **kwargs):
        raise WorkflowyToolError('upstream_outcome_unknown in prose',
                                 error={'code': 'operation_failed', 'message': 'upstream_outcome_unknown'})
    wf.call = prose_only
    assert asyncio.run(cli.write_birth(wf, ROOT, purpose='Purpose')) is None
    out = capsys.readouterr().out
    assert 'Repair:' in out and 'Read back' not in out


def _pin_answers(wf, reply):
    """The in-memory Workflowy answers node.pin with `reply` (MasterSpec §8.2's pins)."""
    original, pins = wf.call, []

    async def call(family, verb, params):
        if (family, verb) == ('node', 'pin'):
            pins.append(params)
            return json.dumps(reply)
        return await original(family, verb, params)
    wf.call = call
    return pins


def test_halt_pins_the_pages_the_program_writes_when_it_resumes(env, capsys):
    wf, cards = env
    wf.root['note'] = ''
    assert cli.main([ROOT, '--purpose', 'Purpose']) == 0
    pins = _pin_answers(wf, {'success': True, 'operation': 'node.pin', 'changed': True, 'warnings': [],
                             'detail': {'success': True, 'refused': [],
                                        'pinned': [{'handle': '[ap:HALT01]', 'node': 'h', 'already': False}]}})
    capsys.readouterr()
    assert cli.main([ROOT, '--result', 'Halted for Dan.', '--halted', '--pin', '[ap:HALT01]', '--pin', '[ap:HUMAN1]',
                     '--by', 'Conductor -001']) == 0
    assert pins == [{'handles': ['[ap:HALT01]', '[ap:HUMAN1]'], 'reason': 'halted: written when the program resumes',
                     'by': 'Conductor -001'}]
    out = capsys.readouterr().out
    assert '📇 Card updated' in out and '📌 pinned for the resume: [ap:HALT01], [ap:HUMAN1]' in out
    assert cards.load(ROOT)['result']['state'] == 'halted'


def test_halt_on_a_daemon_without_node_pin_still_writes_the_card(env, capsys):
    wf, cards = env
    wf.root['note'] = ''
    assert cli.main([ROOT, '--purpose', 'Purpose']) == 0
    _pin_answers(wf, {'success': False, 'operation': None,
                      'error': {'code': 'unknown_operation', 'message': "Unknown node operation 'pin'.",
                                'describe_hint': {'tool': 'node', 'verb': 'describe', 'detail': 'index'}}})
    capsys.readouterr()
    assert cli.main([ROOT, '--result', 'Halted for Dan.', '--halted', '--pin', '[ap:HALT01]']) == 0
    out = capsys.readouterr().out
    assert '📇 Card updated' in out and '(not pinned: the daemon has no node.pin yet)' in out
    assert cards.load(ROOT)['result']['state'] == 'halted'


def test_pin_accompanies_halted(env, capsys):
    wf, cards = env
    wf.root['note'] = ''
    assert cli.main([ROOT, '--result', 'Landed', '--done', '--pin', '[ap:HALT01]']) == 1
    assert '--pin accompanies --halted' in capsys.readouterr().err
    assert not wf.children


# ----------------------------------------------------------------------------- the done call and its HTML report

@pytest.mark.parametrize('rule', [False, True])
def test_a_done_call_names_its_report_or_says_why_none(env, capsys, monkeypatch, rule):
    wf, cards = env
    monkeypatch.setattr(program_cards, 'DONE_NEEDS_REPORT', rule)
    wf.root['note'] = ''
    assert cli.main([ROOT, '--purpose', 'Purpose']) == 0
    capsys.readouterr()
    code = cli.main([ROOT, '--result', 'Landed.', '--done', '--by', 'Conductor -001'])
    if rule:
        err = capsys.readouterr().err
        assert code == 1 and err.startswith('card: ❌ A done Result names its HTML report, or says why there is none.')
        assert 'oc.sh html open --about "[ap:ABC123]"' in err and '(newest on this card: none yet)' in err
        assert cards.load(ROOT)['result'] is None and '**Result**' not in wf.children[0]['note']
    else:
        assert code == 0 and cards.load(ROOT)['result']['text'] == 'Landed.'
    assert cli.main([ROOT, '--result', 'Landed.', '--done', '--no-report', 'a test', '--by', 'Conductor -001']) == 0
    assert cards.load(ROOT)['result']['text'] == 'Landed.\n\nHTML report: none — a test'
    assert 'HTML report: none — a test' in wf.children[0]['note']
    assert cli.main([ROOT, '--result', 'Still going.', '--running']) == 0      # a running Result needs neither


def test_report_names_a_report_on_this_card_and_show_prints_the_part(env, capsys):
    wf, cards = env
    wf.root['note'] = quick_note('done')
    assert cli.main([ROOT, '--purpose', 'Purpose']) == 0
    address = 'https://workstation1.tailnet42a.ts.net:8505/r/RPT001/'
    asyncio.run(cards.write(wf, ROOT, by='oc.sh html', report_add={'id': 'RPT001', 'name': 'The design',
                                                                   'address': address}))
    capsys.readouterr()
    assert cli.main([ROOT, '--result', 'Delivered.', '--report', '[ap:RPT001]', '--show']) == 0
    out = capsys.readouterr().out
    assert f'Delivered.\n\nHTML report → The design · [ap:RPT001] · {address}' in out
    assert '**Reports** · ' in out and f'- The design · [ap:RPT001] · {address}' in out
    assert cards.load(ROOT)['reports']['items'] == [{'id': 'RPT001', 'name': 'The design', 'address': address}]
    assert cli.main([ROOT, '--result', 'Again.', '--report', '[ap:ZZZZZZ]']) == 1
    assert 'HTML report [ap:ZZZZZZ] is not on this card (newest: The design [ap:RPT001])' in capsys.readouterr().err


def test_report_flags_ride_only_with_a_result_and_never_together(env, capsys):
    wf, cards = env
    assert cli.main([ROOT, '--purpose', 'Purpose']) == 0
    for flag in (['--report', '[ap:RPT001]'], ['--no-report', 'why']):
        assert cli.main([ROOT, *flag]) == 1
        assert '--report and --no-report accompany --result' in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main([ROOT, '--result', 'x', '--report', '[ap:RPT001]', '--no-report', 'why'])
    assert cards.load(ROOT)['result'] is None


def test_a_seal_request_is_the_cards_typed_seal_part_never_an_owed_line(env, capsys):
    """R8 (c) of [ap:R8L9XH]: --seal-request writes the card's Seal part beside a Result or alone, never an Owed line;
    the projection carries it as seal_request {why, at, by}; none withdraws it and leaves every other part; a why
    over the limit is refused before anything is written."""
    wf, cards = env
    assert cli.main([ROOT, '--purpose', 'Purpose']) == 0
    wf.root['note'] = quick_note('done')
    assert cli.main([ROOT, '--result', 'It came out.', '--by', 'Conductor -004',
                     '--seal-request', 'done and   nothing owed']) == 0
    card, note = cards.load(ROOT), wf.children[0]['note']
    assert card['seal_request'] == {'why': 'done and nothing owed', 'at': card['result']['at'], 'by': 'Conductor -004'}
    assert card['owed']['items'] == [] and 'Manager:' not in note
    assert '· Conductor -004 · requested\n\ndone and nothing owed' in note
    capsys.readouterr()
    assert cli.main([ROOT, '--seal-request', 'none', '--by', 'Manager']) == 0
    assert 'Card updated' in capsys.readouterr().out
    card = cards.load(ROOT)
    assert card['seal_request'] is None and '**Seal**' not in wf.children[0]['note']
    assert card['result']['text'] == 'It came out.' and card['owed']['items'] == []
    calls = len(wf.calls)
    assert cli.main([ROOT, '--seal-request', 'x' * 1401]) == 1
    assert 'Seal request is 1401 characters' in capsys.readouterr().err and len(wf.calls) == calls
