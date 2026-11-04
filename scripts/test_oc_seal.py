"""oc_seal against a fake daemon: the write order, the archived branch, half-finished seals, Unseal and the reply.

The fake models what the seal script relies on: node.read answers a live or archived handle (archived ones with the
banner), an unknown handle 'did not resolve', a write to an archived node is refused `archived_node_read_only`
before anything happens, and a lost reply can follow a write that DID land. No test touches live Workflowy, the real
Library or scripts/.oc_config.json.
"""
import argparse
import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_seal
import oc_seal_ledger
import oc_history_settings

CORE, DOCK, BOARD = 'PRG001', 'DOCK00', '[ap:BOARD1]'
ARCH = 'archived_node_read_only'


def root_note(seal=None, quick='done', escaped=False):
    q = '&quot;' if escaped else '"'
    note = ('```yaml\nprogram_interface:\n  schema_version: 1\n  seed:\n    kind: quick\n'
            f'  seal: {q + seal + q if seal else "null"}\n  sessions:\n    - number: 1\n'
            f'      opencode_session_id: {q}ses_x{q}\n      report: null\n```\n')
    if quick:
        note += (f'\n```yaml\npolicy:\n  profile: quick\n  job: {q}[ap:JOB001]{q}\n\nquick_state:\n'
                 f'  state: {quick}\n  result: {q}[ap:JOB001]{q}\n  record: {q}did the job{q}\n```\n')
    return note


def seal_note(state='sealed', outcome='completed'):
    return (f'# Program Seal\n\n```yaml\nprogram_seal:\n  schema_version: 1\n  program: "[ap:{CORE}]"\n'
            f'  state: {state}\n  finalized:\n    by_role: program_manager\n    outcome: {outcome}\n'
            '  transitions:\n    - at: "2026-10-01"\n      from: none\n      to: sealed\n```\n\nbody')


class Lost(Exception):
    pass


class FakeDaemon:
    def __init__(self):
        self.nodes, self.writes, self.next_id = {}, [], 0
        self.fail = {}          # 'capture' | 'edit' -> list of ('error', text) | ('lost_after', None) | ('lost', None)

    def add(self, handle, name, note='', parent=None, archived=False):
        self.nodes[handle] = {'name': name, 'note': note, 'parent': parent, 'archived': archived}
        return handle

    def children(self, handle):
        return [h for h, n in self.nodes.items() if n['parent'] == handle]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    def _missing(self, handle):
        return json.dumps({'success': False, 'error': {'code': 'operation_failed', 'message':
                           f'{handle} did not resolve in Workflowy or in the 9 active archive(s)'}})

    async def read_note_text(self, handle):
        node = self.nodes.get(handle)
        if node is None:
            return self._missing(handle)
        banner = '⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY\n' if node['archived'] else ''
        return f"{banner}{handle} {node['name']}\n{node['note']}"

    def _hook(self, kind):
        queue = self.fail.get(kind) or []
        return queue.pop(0) if queue else None

    async def call(self, family, verb, params):
        if (family, verb) == ('node', 'scry'):
            handle = params['root_handle']
            node = self.nodes.get(handle)
            if node is None:
                return self._missing(handle)
            kids = [{'id': h, 'name': f"{h} {self.nodes[h]['name']}", 'note': self.nodes[h]['note']}
                    for h in self.children(handle)]
            body = {'success': True, 'root': {'id': handle, 'name': node['name'], 'note': node['note'],
                                              'parent_id': node['parent']}, 'children': kids}
            if node['archived']:
                body['archive_warning'] = 'ARCHIVED'
            return json.dumps(body)
        if (family, verb) == ('glimpse', 'run'):
            handle = params['root_handle']
            rows = [{'depth': 0, 'uuid': handle, 'name': self.nodes[handle]['name']}]
            rows += [{'depth': 1, 'uuid': h, 'name': f"{h} {self.nodes[h]['name']}"} for h in self.children(handle)]
            return json.dumps({'success': True, 'rows': rows})
        if (family, verb) == ('anchor', 'point.capture'):
            parent = self.nodes.get(params['parent_handle'])
            hook = self._hook('capture')
            if hook and hook[0] == 'error':
                return json.dumps({'success': False, 'error': {'message': hook[1]}})
            if hook and hook[0] == 'lost':
                raise Lost('Workflowy MCP response ended without the request\'s reply; not retried')
            if parent is None:
                return self._missing(params['parent_handle'])
            if parent['archived']:
                return json.dumps({'success': False, 'error': {'code': ARCH, 'message': 'No action was taken'}})
            self.next_id += 1
            handle = f'[ap:SEAL{self.next_id:02d}]'
            self.add(handle, params['name'], params['content'], params['parent_handle'])
            self.writes.append(('capture', params['parent_handle'], handle))
            if hook and hook[0] == 'lost_after':
                raise Lost('reply lost after the capture landed')
            return json.dumps({'success': True, 'ap_id': handle})
        if (family, verb) == ('node', 'edit'):
            node = self.nodes.get(params['node_handle'])
            hook = self._hook('edit')
            if hook and hook[0] == 'error':
                return json.dumps({'success': False, 'error': {'message': hook[1]}})
            if hook and hook[0] == 'lost':
                raise Lost('edit reply lost')
            if node is None:
                return self._missing(params['node_handle'])
            if node['archived']:
                return json.dumps({'success': False, 'error': {'code': ARCH, 'message': 'No action was taken'}})
            if params['note_search'] not in node['note']:
                return json.dumps({'success': False, 'error': {'message': 'note_search not found'}})
            node['note'] = node['note'].replace(params['note_search'], params['note_replace'], 1)
            self.writes.append(('edit', params['node_handle']))
            return json.dumps({'success': True})
        raise AssertionError(f'unexpected call {family}.{verb}')


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setitem(oc_history_settings.DEFAULTS, 'seals_dock', DOCK)
    monkeypatch.setitem(oc_history_settings.DEFAULTS, 'seal_board', BOARD)
    wf = FakeDaemon()
    wf.add(DOCK, '🔒 Seals of archived programs')
    wf.add(f'[ap:{CORE}]', '⚡ QUICK PROGRAM · Test program', root_note())
    state = {'quiet': (True, ['all quiet'], []), 'archives': []}
    monkeypatch.setattr(oc_seal, 'client', lambda: wf)
    monkeypatch.setattr(oc_seal, 'quiescence', lambda rows, program: state['quiet'])
    monkeypatch.setattr(oc_seal, 'start_archive_child', lambda core: state['archives'].append(core))

    async def verify(*a, **k):
        return 'ok', '244'
    monkeypatch.setattr(oc_seal, 'verify_manager_session', verify)          # never the real Manager-session stamp
    monkeypatch.setattr(oc_seal, 'load_config', lambda: {'manager_session': '244'})

    def args(*extra):
        parsed = oc_seal.parser().parse_args([CORE, '--via', 'app:phone', '--json', *extra])
        return parsed

    def guarded(parsed):
        library = oc_history_settings.load().library_dir   # never the real Manager Library
        assert 'ManagerLibrary' not in library and library == oc_history_settings.DEFAULTS['library_dir']
        return asyncio.run(oc_seal.run(parsed))

    def run(*extra):
        return guarded(args(*extra))

    def manager(*extra):
        return guarded(oc_seal.parser().parse_args([CORE, '--authority', "Dan: 'seal it'", *extra]))

    return SimpleNamespace(wf=wf, state=state, run=run, manager=manager, guarded=guarded, root=f'[ap:{CORE}]',
                           args=args)


def reply(capsys):
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def index():
    return oc_seal_ledger.latest().get(CORE)


# ----------------------------------------------------------------------------- live roots


def test_live_seal_writes_capture_then_pointer_then_line(env, capsys):
    assert env.run() == 0
    r = reply(capsys)
    assert (r['ok'], r['result'], r['placement'], r['root_archived']) == (True, 'sealed', 'root', False)
    assert r['writes'] == ['capture', 'pointer', 'index', 'archive_child']
    assert [w[0] for w in env.wf.writes] == ['capture', 'edit']
    seal = r['seal']
    assert f'seal: "{seal}"' in env.wf.nodes[env.root]['note']
    assert env.wf.nodes[seal]['name'] == f'Program Seal · Test program ([ap:{CORE}])'
    assert index()['seal'] == seal and index()['via'] == 'app:phone' and index()['outcome'] == r['outcome']
    assert env.state['archives'] == [CORE]
    assert 'Composed by the Manager App' in env.wf.nodes[seal]['note']
    assert 'actor: "Dan via the Manager App"' in env.wf.nodes[seal]['note']


def test_outcome_rule_auto_and_app_completed_on_unfinished(env, capsys, monkeypatch):
    import program_cards
    monkeypatch.setattr(program_cards.ProgramCards, 'load', lambda self, core: {
        'purpose': {'text': 'p'}, 'result': {'state': 'done', 'text': 'r', 'at': 1}, 'owed': {'items': []}})
    assert env.run() == 0 and reply(capsys)['outcome'] == 'completed'   # finished, card owes nothing
    env.wf.nodes[env.root]['note'] = root_note(quick='halted')
    oc_seal_ledger.append(CORE, 1, None, 'oc_seal', state='reopened')
    env.wf.nodes.pop(next(h for h in list(env.wf.nodes) if h.startswith('[ap:SEAL')))
    monkeypatch.setattr(program_cards.ProgramCards, 'load', lambda self, core: None)
    assert env.run('--outcome', 'completed') == 0
    r = reply(capsys)
    assert r['outcome'] == 'stopped' and any('never completed' in w for w in r['warnings'])


def test_running_refuses_with_nothing_written(env, capsys):
    env.state['quiet'] = (False, [], ['registry -001 ses_x is busy — a conductor working now cannot be sealed'])
    assert env.run() == 1
    r = reply(capsys)
    assert r['refusal']['class'] == 'running' and r['message'].startswith('Running: registry -001')
    assert env.wf.writes == [] and index() is None


def test_unanswering_host_is_transient_not_running(env, capsys):
    env.state['quiet'] = (False, [], ['the Claude host does not answer (x): … not sealing blind'])
    assert env.run() == 1 and reply(capsys)['refusal']['class'] == 'transient'


def test_pause_classes_from_refused_and_lost_writes(env, capsys):
    for hook, cls in ((('error', 'WFB(3) Account writes are blocked until 19:40'), 'account'),
                      (('error', 'WriteGovernorDeferredError: slot is over an hour out'), 'transient'),
                      (('lost', None), 'uncertain')):
        env.wf.fail['capture'] = [hook]
        assert env.run() == 1
        assert reply(capsys)['refusal']['class'] == cls
    assert env.wf.writes == [] and index() is None


def test_child_killed_at_every_step_then_one_press_finishes_with_one_seal(env, capsys, monkeypatch):
    # 1. the capture landed but its reply was lost
    env.wf.fail['capture'] = [('lost_after', None)]
    assert env.run() == 1 and reply(capsys)['refusal']['class'] == 'uncertain'
    # 2. the next press finds the typed child (no second capture), then the pointer reply is lost
    env.wf.fail['edit'] = [('lost', None)]
    assert env.run() == 1
    assert reply(capsys)['refusal']['class'] == 'uncertain'
    # 3. pointer written; the index append dies
    calls = []

    def dead_append(*a, **k):
        calls.append(a)
        raise OSError('killed')
    real_append = oc_seal.oc_seal_ledger.append
    monkeypatch.setattr(oc_seal.oc_seal_ledger, 'append', dead_append)
    assert env.run() == 3
    r = reply(capsys)
    assert r['writes'] == ['pointer'] and r['refusal']['class'] == 'transient' and calls
    # Never monkeypatch.undo(): it would also undo conftest's Library isolation.
    monkeypatch.setattr(oc_seal.oc_seal_ledger, 'append', real_append)
    # 4. the press after that adds only the line
    assert env.run() == 0
    r = reply(capsys)
    assert (r['result'], r['writes']) == ('finished', ['index', 'archive_child'])
    seals = [h for h in env.wf.nodes if h.startswith('[ap:SEAL')]
    assert len(seals) == 1 and index()['seal'] == seals[0]
    assert env.run() == 0 and reply(capsys)['result'] == 'already_sealed'


def test_two_typed_seals_refuse_as_conflict(env, capsys):
    for n in (1, 2):
        env.wf.add(f'[ap:TWO00{n}]', 'Program Seal', seal_note(), parent=env.root)
    assert env.run() == 1 and reply(capsys)['refusal']['class'] == 'conflict'
    assert env.wf.writes == []


def test_pointer_set_no_line_on_an_escaped_root_finishes_with_no_workflowy_write(env, capsys):
    """A 3DDO5P-shaped root: sealed in Workflowy, quotes stored as &quot;, no index line."""
    env.wf.add('[ap:FGYGHG]', 'Program Seal', seal_note(outcome='stopped'))
    env.wf.nodes[env.root].update(note=root_note('[ap:FGYGHG]', quick=None, escaped=True), archived=True)
    assert env.run() == 0
    r = reply(capsys)
    assert (r['result'], r['seal'], r['outcome']) == ('finished', '[ap:FGYGHG]', 'stopped')
    assert env.wf.writes == [] and index()['seal'] == '[ap:FGYGHG]'


def test_unreadable_root_refuses_and_root_missing_is_manager_only(env, capsys):
    env.wf.nodes.pop(env.root)
    assert env.run() == 1 and reply(capsys)['refusal']['class'] == 'unreadable'
    assert env.run('--root-missing') == 2 and reply(capsys)['refusal']['class'] == 'usage'


# ----------------------------------------------------------------------------- archived roots


def test_archived_root_seals_into_the_dock_with_one_write(env, capsys):
    env.wf.nodes[env.root]['archived'] = True
    assert env.run() == 0
    r = reply(capsys)
    assert (r['placement'], r['root_archived'], r['writes'][:2]) == ('dock', True, ['capture_dock', 'index'])
    assert env.wf.writes == [('capture', DOCK, r['seal'])]
    assert 'seal: null' in env.wf.nodes[env.root]['note']          # no pointer, ever
    assert index()['seal'] == r['seal']


def test_archived_switch_at_the_capture(env, capsys):
    """The root was archived between the read and the capture: the capture is refused, the Dock takes it."""
    env.wf.fail['capture'] = [('error', f'{ARCH}: No action was taken')]
    assert env.run() == 0
    r = reply(capsys)
    assert r['placement'] == 'dock' and r['writes'][0] == 'capture_dock' and r['root_archived'] is True
    assert [w[1] for w in env.wf.writes] == [DOCK]


def test_archived_switch_at_the_pointer_keeps_a_seal_that_reads_back(env, capsys):
    env.wf.fail['edit'] = [('error', f'{ARCH}: No action was taken')]
    assert env.run() == 0
    r = reply(capsys)
    assert (r['placement'], r['writes']) == ('root', ['capture', 'index', 'archive_child'])
    assert index()['seal'] == r['seal'] and len([w for w in env.wf.writes if w[0] == 'capture']) == 1


def test_archived_switch_at_the_pointer_recaptures_in_the_dock_when_the_seal_is_gone(env, capsys, monkeypatch):
    original = env.wf.call

    async def call(family, verb, params):
        answer = await original(family, verb, params)
        if (family, verb) == ('anchor', 'point.capture') and params['parent_handle'] == env.root:
            handle = json.loads(answer)['ap_id']
            env.wf.nodes.pop(handle)                    # deleted with the export it raced
            env.wf.nodes[env.root]['archived'] = True
        return answer
    monkeypatch.setattr(env.wf, 'call', call)
    assert env.run() == 0
    r = reply(capsys)
    assert (r['placement'], r['writes'][:2]) == ('dock', ['capture', 'capture_dock'])
    assert index()['seal'] == r['seal'] and env.wf.nodes[r['seal']]['parent'] == DOCK


def test_dock_reuse_c7(env, capsys):
    env.wf.nodes[env.root]['archived'] = True
    env.wf.add('[ap:DOCKS1]', f'Program Seal · Test program ([ap:{CORE}])', seal_note(outcome='stopped'), DOCK)
    assert env.run() == 0
    r = reply(capsys)
    assert (r['result'], r['seal'], r['placement']) == ('finished', '[ap:DOCKS1]', 'dock')
    assert env.wf.writes == [] and index()['seal'] == '[ap:DOCKS1]'


def test_seal_again_on_a_lost_seal_c8(env, capsys):
    env.wf.nodes[env.root]['archived'] = True
    oc_seal_ledger.append(CORE, 5, '[ap:LOST01]', 'oc_seal', outcome='completed')
    assert env.run() == 0
    r = reply(capsys)
    assert r['result'] == 'sealed' and r['placement'] == 'dock' and r['seal'] != '[ap:LOST01]'
    assert any('was lost' in w for w in r['warnings']) and index()['seal'] == r['seal']


def test_lost_seal_on_a_live_root_is_seal_record_missing(env, capsys):
    oc_seal_ledger.append(CORE, 5, '[ap:LOST01]', 'oc_seal')
    assert env.run() == 1
    r = reply(capsys)
    assert r['refusal']['class'] == 'conflict' and 'seal record missing' in r['message'] and env.wf.writes == []


def test_seals_dock_unwritable_is_the_dock_class(env, capsys):
    env.wf.nodes[env.root]['archived'] = True
    env.wf.nodes[DOCK]['archived'] = True
    assert env.run() == 1 and reply(capsys)['refusal']['class'] == 'dock'


# ----------------------------------------------------------------------------- Unseal and Seal again


def test_unseal_then_seal_again_reuses_the_same_note(env, capsys):
    assert env.run() == 0
    seal = reply(capsys)['seal']
    assert env.run('--reopen') == 0
    r = reply(capsys)
    assert (r['result'], r['writes']) == ('reopened', ['note_edit', 'index'])
    assert 'state: reopened' in env.wf.nodes[seal]['note'] and 'to: reopened' in env.wf.nodes[seal]['note']
    assert CORE not in oc_seal_ledger.read() and index()['state'] == 'reopened'
    sealed_at = index()['sealed_at']
    assert env.run() == 0
    r = reply(capsys)
    assert (r['result'], r['seal'], r['writes'][0]) == ('resealed', seal, 'note_edit')
    assert 'state: sealed' in env.wf.nodes[seal]['note'] and len([w for w in env.wf.writes if w[0] == 'capture']) == 1
    assert oc_seal_ledger.read()[CORE]['sealed_at'] >= sealed_at
    assert env.run('--reopen') == 0 and env.run('--reopen') == 0
    assert reply(capsys)['result'] == 'already_open'


def test_unseal_refused_on_an_archived_seal_note_with_nothing_written(env, capsys):
    env.wf.add('[ap:OLDSEA]', 'Program Seal', seal_note(), env.root, archived=True)
    env.wf.nodes[env.root].update(note=root_note('[ap:OLDSEA]'), archived=True)
    oc_seal_ledger.append(CORE, 5, '[ap:OLDSEA]', 'oc_seal')
    before = oc_seal_ledger.latest()
    assert env.run('--reopen') == 1
    r = reply(capsys)
    assert r['refusal']['class'] == 'archived' and "can't be changed" in r['message']
    assert env.wf.writes == [] and oc_seal_ledger.latest() == before


# ----------------------------------------------------------------------------- the rest of the contract


def test_full_program_board_row_anchored_and_star_cleared_for_undo(env, capsys):
    from oc_pins import SessionPins
    env.wf.nodes[env.root]['note'] = root_note(quick=None)
    env.wf.add('[ap:LEDGR1]', 'Ledger #prog-ledger', '| ID | Kind | Summary | Status |\n|---|---|---|---|\n'
               '| CF-171 | defect | one | open |\n| CF-172 | defect | two | open |\n', env.root)
    env.wf.add(BOARD, 'Board', f'- [ap:{CORE}] the program\n- [ap:OTHER1] mentions [ap:{CORE}]\n')
    SessionPins().set(f'program:{CORE}')
    assert env.run('--clear-star') == 0
    r = reply(capsys)
    assert 'board' in r['writes'] and r['star']['key'] == f'program:{CORE}' and r['writes'][-1] == 'star'
    assert env.wf.nodes[BOARD]['note'] == f'- [ap:OTHER1] mentions [ap:{CORE}]\n'
    assert f'program:{CORE}' not in SessionPins().all()
    assert 'CF-171, CF-172' in env.wf.nodes[r['seal']]['note']        # unfated Ledger items named in the seal


def test_locked_program_refuses_after_the_poll(env, capsys, monkeypatch):
    async def held(core, seconds=0):
        raise oc_seal.Refusal('locked', 'Still sealing elsewhere')
        yield  # pragma: no cover
    monkeypatch.setattr(oc_seal, 'program_lock', oc_seal.contextlib.asynccontextmanager(held))
    assert env.run() == 1 and reply(capsys)['refusal']['class'] == 'locked'


def test_program_lock_times_out_with_locked(tmp_path):
    async def go():
        async with oc_seal.program_lock(CORE):
            async with oc_seal.program_lock(CORE, seconds=0.3):
                pass
    with pytest.raises(oc_seal.Refusal) as caught:
        asyncio.run(go())
    assert caught.value.cls == 'locked'


def test_manager_route_keeps_its_authority_and_dry_run(env, capsys):
    args = oc_seal.parser().parse_args([f'[ap:{CORE}]', '--authority', "Dan: 'seal it'", '--dry-run'])
    assert env.guarded(args) == 0
    assert env.wf.writes == [] and index() is None
    args = oc_seal.parser().parse_args([CORE, '--json'])
    assert env.guarded(args) == 2 and reply(capsys)['refusal']['class'] == 'usage'
    args = oc_seal.parser().parse_args([CORE, '--authority', "Dan: 'seal it'", '--json'])
    assert env.guarded(args) == 0
    r = reply(capsys)
    assert r['outcome'] == 'completed' and 'program_manager (Manager-Session 244)' in env.wf.nodes[r['seal']]['note']


def test_archive_child_is_detached_and_low_priority(monkeypatch, tmp_path):
    launches = []
    monkeypatch.setattr(oc_seal, 'subprocess', SimpleNamespace(
        Popen=lambda argv, **kw: launches.append((argv, kw)), DEVNULL=subprocess.DEVNULL, STDOUT=subprocess.STDOUT))
    oc_seal.start_archive_child(CORE)
    argv, kwargs = launches[0]
    assert argv[:3] == [oc_seal.sys.executable, str(oc_seal.Path(oc_seal.__file__).with_name('diagnostic_log.py')), '--run']
    assert argv[3].endswith('/history/history.log')
    assert argv[4:] == ['nice', '-n', '19', 'bash', str(oc_seal.Path(oc_seal.__file__).with_name('oc.sh')),
                    'history', 'archive', '--program', CORE]
    assert kwargs['start_new_session'] is True and kwargs['close_fds'] is True
    assert kwargs['stdout'] == kwargs['stderr'] == subprocess.DEVNULL


def test_archive_start_failure_is_a_warning_not_a_failure(env, capsys, monkeypatch):
    def fail(core):
        raise OSError('cannot spawn\nchild')
    monkeypatch.setattr(oc_seal, 'start_archive_child', fail)
    assert env.run() == 0
    r = reply(capsys)
    assert 'archive_child' not in r['writes'] and any('history archive not started' in w for w in r['warnings'])


def test_transition_edit_appends_at_the_end_of_the_list():
    old, new = oc_seal.transition_edit(seal_note(), to='reopened', outcome=None, actor='Dan', authority='a "b"',
                                       reason='Unseal.')
    assert old in seal_note()
    lines = new.splitlines()
    assert lines.index('    - at: "2026-10-01"') < next(i for i, ln in enumerate(lines) if 'to: reopened' in ln)
    import yaml
    block = yaml.safe_load(new.split('```yaml\n', 1)[1].split('```', 1)[0])['program_seal']
    assert block['state'] == 'reopened' and block['transitions'][-1]['to'] == 'reopened'
    assert block['transitions'][-1]['authority'] == "a 'b'"


def test_unsealed_listing_with_seal_notes_is_read_only(env, capsys, monkeypatch):
    async def listing(wf, under, seals_dock=None):
        return {'schema': 1, 'action': 'list', 'ok': True, 'as_of': 1, 'programs': [], 'warnings': []}

    async def notes(entries, wf):
        return [{'core': core, 'state': 'ok'} for core in entries]
    monkeypatch.setattr(oc_seal.oc_seal_status, 'unsealed', listing)
    monkeypatch.setattr(oc_seal.oc_seal_status, 'seal_notes', notes)
    oc_seal_ledger.append(CORE, 1, '[ap:SEAL01]', 'oc_seal')
    args = oc_seal.parser().parse_args(['--unsealed', '--seal-notes', '--json'])
    assert env.guarded(args) == 0
    assert reply(capsys)['seal_notes'] == [{'core': CORE, 'state': 'ok'}] and env.wf.writes == []


# ----------------------------------------------------------------------------- Audit 1 remediation (W1–W5)


def test_archived_program_unsealed_before_export_seals_again_into_the_dock(env, capsys):
    """W1: the root is archived, its only seal note was archived reopened, the pointer names it, the index's latest
    line is a reopen. A press seals it in the seals Dock; later presses behave as for any Dock-sealed program."""
    env.wf.add('[ap:OLDSEA]', 'Program Seal', seal_note(state='reopened'), env.root, archived=True)
    env.wf.nodes[env.root].update(note=root_note('[ap:OLDSEA]'), archived=True)
    oc_seal_ledger.append(CORE, 5, '[ap:OLDSEA]', 'oc_seal')
    oc_seal_ledger.append(CORE, 5, '[ap:OLDSEA]', 'oc_seal', state='reopened')
    old_note = env.wf.nodes['[ap:OLDSEA]']['note']
    assert env.run() == 0
    r = reply(capsys)
    assert (r['ok'], r['result'], r['placement'], r['refusal']) == (True, 'sealed', 'dock', None)
    seal = r['seal']
    assert seal != '[ap:OLDSEA]' and env.wf.nodes[seal]['parent'] == DOCK and index()['seal'] == seal
    assert env.run() == 0
    assert (lambda r: (r['result'], r['seal']))(reply(capsys)) == ('already_sealed', seal)
    assert env.run('--reopen') == 0
    assert (lambda r: (r['result'], r['seal']))(reply(capsys)) == ('reopened', seal)
    assert 'state: reopened' in env.wf.nodes[seal]['note']
    assert env.run() == 0
    r = reply(capsys)
    assert (r['result'], r['seal'], r['placement']) == ('resealed', seal, 'dock')
    assert index()['seal'] == seal and 'state: sealed' in env.wf.nodes[seal]['note']
    assert env.wf.nodes['[ap:OLDSEA]']['note'] == old_note
    assert [w[0] for w in env.wf.writes] == ['capture', 'edit', 'edit']     # one Dock capture, Unseal, Seal again


class Down:
    """A daemon that refuses the connection when the client opens."""

    async def __aenter__(self):
        raise ConnectionRefusedError(111, 'Connection refused')

    async def __aexit__(self, *exc):
        pass


def one_json(capsys) -> dict:
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1, lines
    return json.loads(lines[0])


def test_unanswering_daemon_is_one_transient_json_reply(env, capsys, monkeypatch):
    """W2: the client's entry raises a connection error: one JSON object, class transient, exit 1."""
    monkeypatch.setattr(oc_seal, 'client', lambda: Down())
    for extra in ((), ('--reopen',)):
        assert env.run(*extra) == 1
        r = one_json(capsys)
        assert (r['ok'], r['result'], r['refusal']['class'], r['writes']) == (False, 'refused', 'transient', [])
        assert r['message'] == "Workflowy didn't answer. Nothing written."
    assert env.guarded(oc_seal.parser().parse_args(['--unsealed', '--json'])) == 1
    r = one_json(capsys)
    assert (r['action'], r['ok'], r['programs']) == ('list', False, None) and "didn't answer" in r['warnings'][0]
    assert index() is None


def test_unexpected_errors_are_refusals_exit_3_after_writes(env, capsys, monkeypatch):
    """W2: an unexpected error is transient before any write, uncertain with exit 3 after; a press finishes."""
    real_title = oc_seal.title_of
    monkeypatch.setattr(oc_seal, 'title_of', lambda *a: {}['boom'])
    assert env.run() == 1
    r = one_json(capsys)
    assert r['refusal']['class'] == 'transient' and 'Nothing written' in r['message'] and env.wf.writes == []
    monkeypatch.setattr(oc_seal, 'title_of', real_title)
    calls = []

    def quiet_then_broken(rows, program):
        calls.append(program)
        if len(calls) > 1:
            raise KeyError('the re-check broke')
        return True, ['all quiet'], []
    monkeypatch.setattr(oc_seal, 'quiescence', quiet_then_broken)
    assert env.run() == 3
    r = one_json(capsys)
    assert r['refusal']['class'] == 'uncertain' and r['writes'] == ['capture', 'pointer', 'index', 'archive_child']
    assert 'Press again to finish' in r['message']
    assert env.run() == 0 and one_json(capsys)['result'] == 'already_sealed'


def test_dry_run_writes_nothing_on_existing_records(env, capsys):
    """W4 (F13): --dry-run with --reopen, on Seal again, and on an already-sealed program with --clear-star."""
    from oc_pins import SessionPins

    def snapshot():
        return (list(env.wf.writes), Path(oc_history_settings.load().mark_path('seals')).read_bytes(),
                SessionPins().all(), list(env.state['archives']), {h: n['note'] for h, n in env.wf.nodes.items()})
    assert env.run() == 0
    seal = reply(capsys)['seal']
    SessionPins().set(f'program:{CORE}')
    before = snapshot()
    assert env.manager('--dry-run', '--clear-star') == 0
    assert 'would clear the program ★' in capsys.readouterr().out
    assert snapshot() == before and f'program:{CORE}' in SessionPins().all()
    assert env.manager('--reopen', '--dry-run') == 0
    assert 'DRY RUN — would unseal' in capsys.readouterr().out
    assert snapshot() == before and 'state: sealed' in env.wf.nodes[seal]['note']
    assert env.run('--reopen') == 0
    capsys.readouterr()
    before = snapshot()
    assert env.manager('--dry-run') == 0
    assert f'DRY RUN — would seal {seal} again' in capsys.readouterr().out
    assert snapshot() == before and 'state: reopened' in env.wf.nodes[seal]['note']


def test_dry_run_finish_and_root_missing_write_nothing(env, capsys):
    env.wf.fail['capture'] = [('lost_after', None)]        # a typed seal under the root, no pointer, no line
    assert env.run() == 1
    capsys.readouterr()
    writes = list(env.wf.writes)
    assert env.manager('--dry-run') == 0
    assert 'would finish' in capsys.readouterr().out and env.wf.writes == writes and index() is None
    env.wf.nodes.pop(env.root)
    assert env.manager('--root-missing', '--dry-run') == 0
    assert 'DRY RUN' in capsys.readouterr().out and env.wf.writes == writes and index() is None


def test_client_survives_the_daemons_idle_close(monkeypatch):
    """W5: the daemon closes a keep-alive connection after every answer, as uvicorn does after 5 s idle; the client's
    next call still succeeds, and nothing is sent twice."""
    import http.server
    import threading
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *a):
            pass

        def _answer(self, status, payload=None):
            body = json.dumps(payload).encode() if payload is not None else b''
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Mcp-Session-Id', 'session-1')
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True          # keep-alive promised, then closed

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            seen.append(body['method'])
            if 'id' not in body:
                return self._answer(202)
            result = ({'protocolVersion': '2025-03-26', 'capabilities': {}, 'serverInfo': {'name': 'fake', 'version': '1'}}
                      if body['method'] == 'initialize' else {'content': [{'type': 'text', 'text': f'answer {len(seen)}'}]})
            self._answer(200, {'jsonrpc': '2.0', 'id': body['id'], 'result': result})

        def do_DELETE(self):
            self._answer(200)

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv('WORKFLOWY_MCP_URL', f'http://127.0.0.1:{server.server_address[1]}/mcp')
    monkeypatch.setenv('WORKFLOWY_BROKER_TOKEN', 'test-token')

    async def go():
        async with oc_seal.client() as wf:
            first = await wf.call('node', 'read', {'node_handle': '[ap:X]'})
            await asyncio.sleep(0.2)                 # idle: the daemon has closed the connection
            second = await wf.call('node', 'read', {'node_handle': '[ap:X]'})
        return first, second
    try:
        answers = asyncio.run(go())
    finally:
        server.shutdown()
        server.server_close()
    assert answers == ('answer 3', 'answer 4')
    assert seen == ['initialize', 'notifications/initialized', 'tools/call', 'tools/call']
