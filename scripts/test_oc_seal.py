"""oc_seal against a fake daemon: the write order, archived roots, half-finished seals, Unseal and the reply.

The fake models what the seal script relies on: node.read answers a live or archived handle (archived ones with the
banner), an unknown handle 'did not resolve', a write to an archived node is refused `archived_node_read_only`
before anything happens, and a lost reply can follow a write that DID land. The root's `program_interface` block is
its bounded tenure mirror (read, never authority: the seat authority is the fixture's private engine store). No test
touches live Workflowy, the real Library or scripts/.oc_config.json.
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
import oc_seal_status
import oc_history_settings
import oc_registry
from engine.store import Store

CORE, DOCK, BOARD = 'PRG001', 'DOCK00', '[ap:BOARD1]'
ARCH = 'archived_node_read_only'


@pytest.fixture(autouse=True)
def _clear_registry_cache():
    """W4-A retired the archive reader and its process cache; there is nothing to clear between tests."""
    yield


def seed_mark_store(when=0.0):
    """This test's own migrated engine mark store (W5-A): the stars these seal paths now answer from.
    Fixture admission records migrated_at through the engine's own test hook; production still
    admits only the one-time import."""
    from engine.mark import MarkStore, schema
    from engine.store import Store
    with Store.open() as store:
        schema.ensure(store)
        return MarkStore(store, clock=lambda: when).mark_migrated_for_test(ts=when)


def mark_snapshot():
    """The exact mark rows a read-only run must leave untouched."""
    import sqlite3
    from engine.store import default_path
    with sqlite3.connect(default_path()) as db:
        db.row_factory = sqlite3.Row
        return {table: [dict(row) for row in db.execute(f'SELECT * FROM {table} ORDER BY rowid')]
                for table in ('mark_marks', 'mark_tag_defs', 'mark_notes', 'mark_note_parts',
                              'mark_views', 'mark_history')}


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
        self.fail = {}          # 'capture' | 'edit' | 'append_note' -> list of ('error', text) | ('lost_after', None) | ('lost', None)

    def add(self, handle, name, note='', parent=None, archived=False):
        self.nodes[handle] = {'name': name, 'note': note, 'parent': parent, 'archived': archived}
        return handle

    def kids(self, handle):
        return [h for h, n in self.nodes.items() if n['parent'] == handle]

    async def children(self, handle):
        """The direct children as [{uuid, name}] (the shape an older registry reader used)."""
        return [{'uuid': h, 'name': self.nodes[h]['name']} for h in self.kids(handle)]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    def _missing(self, handle):
        return json.dumps({'success': False, 'error': {'code': 'not_found', 'message':
                           f'{handle} did not resolve in Workflowy or in the 9 active archive(s)'}})

    async def read_note_text(self, handle):
        node = self.nodes.get(handle)
        if node is None:
            return self._missing(handle)
        banner = '⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY\n' if node['archived'] else ''
        return f"{banner}{handle} {node['name']}\n{node['note']}"

    async def read_note(self, handle):
        """(name line, note body) like Workflowy.read_note: an error reply raises, the banner is stripped."""
        from workflowy_invocation import WorkflowyToolError, tool_error
        txt = await self.read_note_text(handle)
        try:
            j = json.loads(txt)
        except json.JSONDecodeError:
            j = None
        if isinstance(j, dict) and (j.get('error') or j.get('success') is False):
            raise WorkflowyToolError(json.dumps(j['error'])[:300], error=tool_error(j))
        if txt.startswith('⚠️⚠️⚠️ ARCHIVED NODE'):
            _, _, txt = txt.partition('\n')
        first, _, rest = txt.partition('\n')
        return first, rest

    def _hook(self, kind):
        queue = self.fail.get(kind) or []
        return queue.pop(0) if queue else None

    async def call(self, family, verb, params):
        if (family, verb) == ('node', 'scry'):
            handle = params['root_handle']
            node = self.nodes.get(handle)
            if node is None:
                return self._missing(handle)
            kids = [{'id': h, 'name': f"{h} {self.nodes[h]['name']}", 'note': self.nodes[h]['note'],
                     'completed': self.nodes[h].get('completed', False)}
                    for h in self.kids(handle)]
            if params.get('output_file'):
                Path(params['output_file']).write_text(json.dumps({
                    'export_root_id': handle, 'export_root_children_status': 'complete', 'nodes': kids}))
                return json.dumps({'success': True, 'mode': 'file', 'node_count': len(kids) + 1})
            body = {'success': True, 'root': {'id': handle, 'name': node['name'], 'note': node['note'],
                                              'parent_id': node['parent']}, 'children': kids}
            if node['archived']:
                body['archive_warning'] = 'ARCHIVED'
            return json.dumps(body)
        if (family, verb) == ('glimpse', 'run'):
            handle = params['root_handle']
            rows = [{'depth': 0, 'uuid': handle, 'name': self.nodes[handle]['name']}]
            rows += [{'depth': 1, 'uuid': h, 'name': f"{h} {self.nodes[h]['name']}"} for h in self.kids(handle)]
            return json.dumps({'success': True, 'rows': rows})
        if (family, verb) == ('anchor', 'point.capture'):
            parent = self.nodes.get(params['parent_handle'])
            hook = self._hook('capture')
            if hook and hook[0] == 'error':
                err = hook[1] if isinstance(hook[1], dict) else {'code': 'operation_failed', 'message': hook[1]}
                return json.dumps({'success': False, 'error': err})
            if hook and hook[0] == 'lost':
                raise Lost('Workflowy MCP response ended without the request\'s reply; not retried')
            if parent is None:
                return self._missing(params['parent_handle'])
            if parent['archived']:
                return json.dumps({'success': False, 'error': {'code': ARCH, 'message': 'No action was taken'}})
            self.next_id += 1
            prefix = 'SEAL' if 'Program Seal' in str(params.get('name') or '') else 'ARCH'
            handle = f'[ap:{prefix}{self.next_id:02d}]'
            self.add(handle, params['name'], params['content'], params['parent_handle'])
            self.writes.append(('capture', params['parent_handle'], handle))
            if hook and hook[0] == 'lost_after':
                raise Lost('reply lost after the capture landed')
            return json.dumps({'success': True, 'ap_id': handle, 'detail': {'ap_id': handle}})
        if (family, verb) == ('node', 'edit'):
            node = self.nodes.get(params['node_handle'])
            hook = self._hook('edit')
            if hook and hook[0] == 'error':
                err = hook[1] if isinstance(hook[1], dict) else {'code': 'operation_failed', 'message': hook[1]}
                return json.dumps({'success': False, 'error': err})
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
        if (family, verb) == ('node', 'append_note'):
            node = self.nodes.get(params['node_handle'])
            hook = self._hook('append_note')
            if hook and hook[0] == 'error':
                err = hook[1] if isinstance(hook[1], dict) else {'code': 'operation_failed', 'message': hook[1]}
                return json.dumps({'success': False, 'error': err})
            if hook and hook[0] == 'lost':
                raise Lost('append_note reply lost')
            if node is None:
                return self._missing(params['node_handle'])
            if node['archived']:
                return json.dumps({'success': False, 'error': {'code': ARCH, 'message': 'No action was taken'}})
            node['note'] += params.get('separator', '\n') + params['text']
            self.writes.append(('append_note', params['node_handle']))
            if hook and hook[0] == 'lost_after':
                raise Lost('reply lost after the append landed')
            return json.dumps({'success': True})
        raise AssertionError(f'unexpected call {family}.{verb}')


@pytest.fixture
def env(monkeypatch, tmp_path):
    seed_mark_store()                    # the seal's ★ read and clear answer from the engine mark store (W5-A)
    monkeypatch.setenv('OC_ARCHIVE_CUT_SCRY_DIR', str(tmp_path / 'scry'))
    monkeypatch.setenv('OC_ARCHIVE_CUT_KEYSTONE_DIR', str(tmp_path / 'keystones'))
    (tmp_path / 'keystones').mkdir()
    monkeypatch.setitem(oc_history_settings.DEFAULTS, 'seals_dock', DOCK)
    monkeypatch.setitem(oc_history_settings.DEFAULTS, 'seal_board', BOARD)
    # The seal records live in the engine store: keep every opening off the live one and past the cutover gate.
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'engine'))
    import engine.prog as prog
    with Store.open() as store:
        prog.ensure(store)
        prog.ProgRecords(store).mark_migrated()
        prog.ProgRecords(store).mark_engine_typed_migrated()

    # W3-A's engine.dk is not joined on this base. The Docket half of the atomic seal is exercised by the immutable
    # acceptance test at the W4-B join; these tests prove the Workflowy write order, the record and the reply.
    def open_without_docket(store):
        from engine.msg import Mail
        from engine.seats import load as load_roles, tenures
        mail = Mail(store)
        prog.ensure(store)
        Mail.ensure(store)
        tenures.ensure(store)
        return prog.ProgRecords(store, mail=mail, docket=None, roles=load_roles())
    monkeypatch.setattr(oc_seal, '_open_prog_records', open_without_docket)
    wf = FakeDaemon()
    wf.add(DOCK, '🔒 Seals of archived programs')
    wf.add(f'[ap:{CORE}]', '⚡ QUICK PROGRAM · Test program', root_note())
    # W4-A: the root's pre-cutover registry lands in the one tenure authority, so the seal ends a real tenure.
    from fixtures.w1_fixtures import prepare_file_store, seed_tenures_from_note
    store = prepare_file_store()
    with store.write("seats") as tx:
        seed_tenures_from_note(tx, root_note(), f'[ap:{CORE}]')
    store.close()
    state = {'quiet': (True, ['all quiet'], []), 'archives': []}
    monkeypatch.setattr(oc_seal, 'client', lambda: wf)
    real_quiescence = oc_seal.quiescence
    monkeypatch.setattr(oc_seal, 'quiescence', lambda rows, program: state['quiet'])
    monkeypatch.setattr(oc_seal, 'start_archive_child', lambda core: state['archives'].append(core))

    async def verify(*a, **k):
        return 'ok', '244'
    monkeypatch.setattr(oc_seal, 'verify_manager_session', verify)          # never the real Manager-session stamp
    monkeypatch.setattr(oc_seal, '_primary_manager_session', lambda: '244')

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
                           args=args, real_quiescence=real_quiescence)


def reply(capsys):
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def index():
    return oc_seal_ledger.latest().get(CORE)


def test_every_seal_finalizer_removes_queue_but_dry_run_does_not(env, monkeypatch):
    import oc_allocator_queue
    events = []
    async def event(program, args=None, **kw):
        events.append((program, kw))
    monkeypatch.setattr(oc_allocator_queue, "event", event)
    assert env.manager("--dry-run") == 0 and not events
    assert env.run() == 0
    assert events == [(env.root, {"remove": True, "fact": "removed on seal"})]
    assert env.run() == 0 and len(events) == 2  # An already sealed retry heals a stale entry.
    assert env.run("--reopen", "--keep-hold") == 0
    assert events[-1] == (env.root, {"resume": True, "fact": "quick program reopened"})


# ----------------------------------------------------------------------------- live roots


def test_live_seal_writes_capture_then_pointer_then_line(env, capsys):
    assert env.run() == 0
    r = reply(capsys)
    assert (r['ok'], r['result'], r['placement'], r['root_archived']) == (True, 'sealed', 'root', False)
    assert r['writes'] == ['capture', 'pointer', 'index', 'registry', 'archive_child']
    kinds = [w[0] for w in env.wf.writes]
    assert kinds[:2] == ['capture', 'edit']            # the seal note, then the root's seal pointer
    assert kinds.count('capture') == 1                 # the seal note alone: the sessions-archive capture is retired
    seal = r['seal']
    assert f'seal: "{seal}"' in env.wf.nodes[env.root]['note']
    assert env.wf.nodes[seal]['name'] == f'Program Seal · Test program ([ap:{CORE}])'
    assert env.wf.nodes[seal]['parent'] == env.root
    assert index()['seal'] == seal and index()['via'] == 'app:phone' and index()['outcome'] == r['outcome']
    assert env.state['archives'] == [CORE]
    assert 'Composed by the Manager App' in env.wf.nodes[seal]['note']
    assert 'actor: "Dan via the Manager App"' in env.wf.nodes[seal]['note']
    # W4-A: the seal ends the program's open Conductor tenure in seats_tenures and leaves the root its bounded
    # mirror (the just-ended row keeps its place); no archive part is written or read.
    from fixtures.w1_fixtures import prepare_file_store
    store = prepare_file_store()
    try:
        ended = store.read("SELECT number, session, state, ending FROM seats_tenures WHERE scope=? ORDER BY number",
                           (f'program:[ap:{CORE}]',))
    finally:
        store.close()
    assert [(row['number'], row['session'], row['state'], row['ending']) for row in ended] == \
        [(1, 'ses_x', 'ended', 'sealed')]
    _span, _indent, records = oc_registry.sessions_block(env.wf.nodes[env.root]['note'])
    assert [row[0]['number'] for row in records] == [1]
    assert records[0][0]['opencode_session_id'] == 'ses_x'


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
    for hook, cls in ((('error', {'code': 'account_write_blocked', 'message': 'WFB(3) Account writes are blocked'}), 'account'),
                      (('error', {'code': 'rate_limited', 'message': 'HTTP 429'}), 'account'),
                      (('error', {'code': 'write_forbidden', 'message': 'HTTP 403'}), 'account'),
                      (('error', {'code': 'operation_failed', 'message': 'WFB(3) 429 403 rate limit prose only'}), 'transient'),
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
    # 3. pointer written; the seal record write dies
    calls = []

    def dead_open(store):
        calls.append(store)
        raise OSError('killed')
    real_open = oc_seal._open_prog_records
    monkeypatch.setattr(oc_seal, '_open_prog_records', dead_open)
    assert env.run() == 3
    r = reply(capsys)
    assert r['writes'] == ['pointer'] and r['refusal']['class'] == 'transient' and calls
    # Never monkeypatch.undo(): it would also undo conftest's Library isolation.
    monkeypatch.setattr(oc_seal, '_open_prog_records', real_open)
    # 4. the press after that adds only the line
    assert env.run() == 0
    r = reply(capsys)
    assert (r['result'], r['writes']) == ('finished', ['index', 'registry', 'archive_child'])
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
    env.wf.fail['capture'] = [('error', {'code': ARCH, 'message': 'No action was taken'})]
    assert env.run() == 0
    r = reply(capsys)
    assert r['placement'] == 'dock' and r['writes'][0] == 'capture_dock' and r['root_archived'] is True
    assert [w[1] for w in env.wf.writes] == [DOCK]


def test_archived_switch_at_the_pointer_keeps_a_seal_that_reads_back(env, capsys):
    env.wf.fail['edit'] = [('error', {'code': ARCH, 'message': 'No action was taken'})]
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


@pytest.mark.parametrize('err, expected', [
    ({'code': 'not_found', 'message': 'missing dock'}, 'dock'),
    ({'code': ARCH, 'message': 'dock archived'}, 'dock'),
    ({'code': 'mutation_region_error', 'message': 'bad parent', 'extra': {'reason': 'unresolvable_region'}}, 'dock'),
    ({'code': 'mutation_region_error', 'message': 'bad parent', 'extra': {'reason': 'malformed_region'}}, 'dock'),
    ({'code': 'mutation_region_error', 'message': 'busy region', 'extra': {'reason': 'region_busy'}}, 'transient'),
    ({'code': 'account_write_blocked', 'message': 'blocked'}, 'account'),
    ({'code': 'rate_limited', 'message': '429'}, 'account'),
    ({'code': 'write_forbidden', 'message': '403'}, 'account'),
    ({'code': 'operation_failed', 'message': 'did not resolve archived_node_read_only'}, 'transient'),
])
def test_capture_dock_routes_typed_codes_and_mutation_region_reasons(env, capsys, err, expected):
    env.wf.nodes[env.root]['archived'] = True
    env.wf.fail['capture'] = [('error', err)]
    assert env.run() == 1
    assert reply(capsys)['refusal']['class'] == expected


def test_root_children_archived_fallback_uses_typed_code_only(env, monkeypatch):
    import oc_archive_cut
    from workflowy_invocation import WorkflowyToolError

    env.wf.add('[ap:KID001]', 'Child note', 'body', parent=env.root)

    async def typed_archived(*args, **kwargs):
        raise WorkflowyToolError('node.scry: archived', error={'code': ARCH, 'message': 'archived'})

    monkeypatch.setattr(oc_archive_cut, 'scry_source', typed_archived)
    kids = asyncio.run(oc_seal.root_children(env.wf, CORE))
    assert any(k['id'] == '[ap:KID001]' for k in kids)

    async def prose_archived(*args, **kwargs):
        raise WorkflowyToolError('node.scry: archived_node_read_only',
                                 error={'code': 'operation_failed', 'message': 'archived_node_read_only'})

    monkeypatch.setattr(oc_archive_cut, 'scry_source', prose_archived)
    with pytest.raises(RuntimeError):
        asyncio.run(oc_seal.root_children(env.wf, CORE))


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
    assert 'state: sealed' in env.wf.nodes[seal]['note']
    assert len([n for n in env.wf.nodes.values() if n['name'].startswith('Program Seal')]) == 1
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
    assert r['refusal']['class'] == 'uncertain' and r['writes'] == ['capture', 'pointer', 'index', 'registry',
                                                                    'archive_child']
    assert 'Press again to finish' in r['message']
    assert env.run() == 0 and one_json(capsys)['result'] == 'already_sealed'


def test_dry_run_writes_nothing_on_existing_records(env, capsys):
    """W4 (F13): --dry-run with --reopen, on Seal again, and on an already-sealed program with --clear-star."""
    from oc_pins import SessionPins

    def snapshot():
        with Store.reader() as reader:
            tables = [row[0] for row in reader.read(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            records = {name: sorted((tuple(row) for row in reader.read(f'SELECT * FROM "{name}"')), key=repr)
                       for name in tables}
        return (list(env.wf.writes), records, SessionPins().all(), list(env.state['archives']),
                {h: n['note'] for h, n in env.wf.nodes.items()})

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


# ----------------------------------------------------------------------------- the registry, whole


def with_archive(note, handle='[ap:ARCH01]', version=1):
    """The root's rows plus a retired `sessions_archive` pointer: `parse_root` must never follow it."""
    return note.replace('  sessions:',
                        f'  sessions_archive: "{handle}"\n  sessions_archive_version: {version}\n  sessions:', 1)


def opencode_session(sid, parent=None, program=None, kind=None):
    from test_engine_meta import T0
    return {'id': sid, 'title': sid, 'parentID': parent, 'time': {'created': T0 * 1000, 'updated': T0 * 1000},
            'metadata': {k: v for k, v in (('program', program), ('kind', kind)) if v}}


def _owned_meta_readers(monkeypatch, meta):
    """Return a separately owned real store reader so Room can close its copy without closing the fixture."""
    import oc_meta
    from engine.meta import Meta
    from engine.seats import Seats
    from engine.store import Store

    def open_meta(**_kw):
        store = Store.memory()
        meta.store.db.backup(store.db)
        return Meta(store, Seats(store), feeds=meta.feeds, clock=meta.clock)

    monkeypatch.setattr(oc_meta, 'open_meta', open_meta)


def program_core(monkeypatch, **facts):
    """The real Program Core (Meta) over these facts, indexed as the keeper's step indexes them, handed to the seal
    through oc_meta.open_meta (the conftest fence refuses the live one)."""
    from test_engine_meta import meta_indexed
    meta = meta_indexed(**facts)
    _owned_meta_readers(monkeypatch, meta)
    return meta


def test_quiescence_sees_archived_rows_and_their_descendants(env, capsys, monkeypatch):
    """A row that left the root still owns its session tree: the seal reads the program's whole tenure history from
    seats_tenures, and Program Core links a child to the tenure row that started it (by its parent), so a busy
    descendant blocks the seal; every session quiet, the same seal goes through. The root's bounded mirror names only
    the latest rows, so these older tenures are visible only through the authority, never the note."""
    from fixtures.w1_fixtures import prepare_file_store, put_tenures
    store = prepare_file_store()
    with store.write("seats") as tx:      # rows 2 and 3 left the root long ago; the authority kept every one
        put_tenures(tx, f'[ap:{CORE}]', [{'number': 2, 'session': 'ses_arch', 'state': 'stopped'},
                                         {'number': 3, 'session': 'ses_arch3', 'state': 'stopped'}])
    store.close()
    monkeypatch.setattr(oc_seal, 'quiescence', env.real_quiescence)
    authority = prepare_file_store()          # the Meta reads this same store: the tenure authority, not a memory copy
    registry = [{'number': n, 'opencode_session_id': sid} for n, sid in ((1, 'ses_x'), (2, 'ses_arch'), (3, 'ses_arch3'))]
    meta = program_core(monkeypatch, store=authority,
                        roots={env.root: {'name': 'Test program', 'note': root_note(), 'registry': registry}},
                        opencode=[opencode_session('ses_arch'), opencode_session('ses_kid', parent='ses_arch'),
                                  opencode_session('ses_arch3')])
    meta.feeds['opencode'].busy = {'ses_kid'}                       # turned busy since the keeper's last pass
    assert env.run() == 1
    r = reply(capsys)
    assert r['refusal']['class'] == 'running'
    assert 'ses_kid' in r['message'] and 'busy now' in r['message']
    assert env.wf.writes == [] and index() is None
    meta.feeds['opencode'].busy = set()                             # every session quiet: the same seal goes through
    assert env.run() == 0
    r = reply(capsys)
    assert r['result'] == 'sealed'
    assert 'registry -003 ses_arch3 idle' in r['notes'] and 'registry -001 ses_x ended' in r['notes']


def test_the_seal_asks_program_core_who_is_in_the_program_and_whether_each_is_quiet(monkeypatch):
    """M1-seal (spec VXED27 §5 M7): the members are Program Core's (a seat by its stamp, a helper by its seat, a child
    by its parent, a session History pruned), each read from its backend now: a busy seat or a busy helper blocks, a
    session History pruned is listed and ended, never a blocker; all quiet, the program is clear."""
    from test_engine_meta import C1, H1, W1, card
    prog = f'[ap:{CORE}]'
    registry = [{'number': 1, 'execution': {'backend': 'claude', 'id': C1}}]
    meta = program_core(monkeypatch, roots={prog: {'name': 'Test program', 'note': root_note(), 'registry': registry}},
                        claude=[card(C1, program=prog, title=f'{prog}-001 · Test'),
                                card(W1, program=prog, parent=C1, role='worker'),
                                card(H1, program=None, parent=W1, role='helper', labels={'parent_seat': W1})],
                        opencode=[opencode_session('ses_fork', program=prog, kind='seat')],
                        history={prog: [{'id': 'ses_gone', 'backend': 'opencode', 'kind': 'session'}]})
    rows = [{'number': 1, 'execution': {'backend': 'claude', 'id': C1}}]
    meta.feeds['claude'].put(card(W1, program=prog, parent=C1, role='worker', busy=True))
    clear, notes, blockers = oc_seal.quiescence(rows, prog)
    assert not clear and len(blockers) == 1 and W1 in blockers[0] and 'busy now' in blockers[0]
    # six: the four live members, the History-pruned session, and ses_x, the root mirror's own row (no backend holds
    # it, so it reads ended); the one bound registry row above is its number label.
    assert notes[0].startswith('Program Core: 6 session(s) of the program read now (1 by its registry)')
    assert '1 busy · 2 ended · 3 idle' in notes[0]
    assert 'registry -001 ' + C1 + ' idle' in notes
    meta.feeds['claude'].put(card(W1, program=prog, parent=C1, role='worker'))
    meta.feeds['opencode'].busy = {'ses_fork'}
    clear, notes, blockers = oc_seal.quiescence(rows, prog)
    assert not clear and 'ses_fork' in blockers[0]
    meta.feeds['opencode'].busy = set()
    clear, notes, blockers = oc_seal.quiescence(rows, prog)
    assert clear, blockers
    assert '2 ended' in notes[0] and '4 idle' in notes[0]            # ses_gone and ses_x: no backend holds either


def test_an_app_press_on_a_done_card_with_only_a_typed_seal_request_records_completed():
    """R8 (c), (e) of [ap:R8L9XH] (a pin): the program's request that the Manager seal it is typed on the card, never an
    Owed line, so Dan's App press (auto) on a done card that owes nothing else records completed; a real Owed item
    still makes it stopped."""
    args = oc_seal.parser().parse_args([CORE, '--via', 'app:phone'])
    reply = oc_seal.Reply('seal', CORE, 'app:phone', True)
    card = {'result': {'state': 'done', 'at': 100, 'text': 'done'}, 'owed': {'items': []},
            'seal_request': {'by': 'Conductor -001', 'at': 101, 'why': 'finished'}}
    parsed = {'kind': 'quick', 'quick_state': {'state': 'done'}}
    assert oc_seal.resolve_outcome(args, parsed, card, reply) == ('completed', True)
    owing = {**card, 'owed': {'items': ['Dan: review the report']}}
    assert oc_seal.resolve_outcome(args, parsed, owing, reply)[0] == 'stopped'


def test_the_seal_never_seals_blind_through_program_core(monkeypatch):
    """A source Program Core cannot read now (the Claude host, OpenCode, the records), or an index that is not current
    (the sessions it links), is "can't tell": every such blocker says not sealing blind. History unread is a note: a
    pruned session cannot run."""
    import oc_meta
    from test_engine_meta import C1, card, meta_over
    prog = f'[ap:{CORE}]'
    registry = [{'number': 1, 'execution': {'backend': 'claude', 'id': C1}}]
    roots = {prog: {'name': 'Test program', 'note': root_note(), 'registry': registry}}
    claude = [card(C1, program=prog, title=f'{prog}-001 · Test')]
    rows = [{'number': 1, 'execution': {'backend': 'claude', 'id': C1}}]
    for silent, word in ((('claude',), 'the Claude host'), (('opencode',), 'OpenCode'), (('records',), 'Workflowy')):
        program_core(monkeypatch, roots=roots, claude=claude)
        meta = oc_meta.open_meta()
        for verb in ('select', 'session', 'active', 'root', 'registry', 'children', 'socket'):
            for name in silent:
                if hasattr(meta.feeds[name], verb):
                    monkeypatch.setattr(meta.feeds[name], verb, lambda *a, **k: (_ for _ in ()).throw(OSError('down')))
        clear, notes, blockers = oc_seal.quiescence(rows, prog)
        assert not clear and blockers and all('not sealing blind' in b for b in blockers), (silent, blockers)
        assert any(b.startswith(word) for b in blockers), (silent, blockers)
    cold = meta_over(roots=roots, claude=claude,
                     opencode=[opencode_session('ses_x')])           # no index: its linked sessions unread
    _owned_meta_readers(monkeypatch, cold)
    clear, notes, blockers = oc_seal.quiescence(rows, prog)
    assert not clear and len(blockers) == 1 and "index is not current" in blockers[0]
    assert 'not sealing blind' in blockers[0]
    meta = program_core(monkeypatch, roots=roots, claude=claude, history={prog: []})
    monkeypatch.setattr(meta.feeds['history'], 'pruned', lambda *a, **k: (_ for _ in ()).throw(OSError('down')))
    clear, notes, blockers = oc_seal.quiescence(rows, prog)
    assert clear and any(n.startswith("History's pruned sessions could not be read") for n in notes)


def test_parse_root_stays_pure_and_never_follows_the_archive():
    note = with_archive(root_note())
    parsed = oc_seal_status.parse_root(note)
    assert [row['number'] for row in parsed['rows']] == [1]
    assert parsed['pointer'] is None and parsed['program'] is True






# ------------------------------------------------- U03: Dan's pause and the automatic (daily) seal (§6.5, §5.4)


def paused(env, **kw):
    """Dan's pause as the typed authority (prog_records(kind='pause')) on the isolated engine store the seal probes."""
    from engine.prog import ProgRecords
    from engine.store import Store
    from test_engine_meta import PAUSED
    store = Store.open()
    try:
        values = {"by": "Dan", "via": "app:desktop", "paused_at": PAUSED,
                  "why": "coming back to it after the trial", **kw}
        return ProgRecords(store, clock=lambda: PAUSED).set_pause(f'[ap:{CORE}]', **values)
    finally:
        store.close()


def unpaused(env):
    """Dan's unpause is gone from the typed store entirely: the probe answers a clean absence (no pause row)."""
    from engine.store import Store
    store = Store.open()
    try:
        with store.write("prog") as tx:
            tx.execute("DELETE FROM prog_records WHERE program = ? AND kind = 'pause'", (f'[ap:{CORE}]',))
    finally:
        store.close()


def core_over(env, monkeypatch, **facts):
    """The real Program Core (Meta) over this env's facts, its records reading the fake daemon's root as it is NOW, so a
    note changed after discovery is what the next answer reads; the seal consumes the real Room projection. Its Meta
    sits on the same isolated engine store the typed pause authority and the seal's probe read."""
    import oc_meta
    from engine.meta import rules
    from engine.room import Room
    from engine.store import Store
    from test_engine_meta import meta_indexed
    meta = meta_indexed(roots={f'[ap:{CORE}]': {'name': 'Test program', 'note': env.wf.nodes[env.root]['note'],
                                                'registry': []}}, store=Store.open(), **facts)

    def root(handle):
        node = env.wf.nodes.get(rules.program_handle(handle) or handle)
        return None if node is None else {'name': node['name'], 'note': node['note'], 'id': 'root-uuid'}
    meta.feeds['records'].root = root
    monkeypatch.setattr(oc_meta, 'open_meta', lambda **_: meta)
    real_open = Room.open                 # the tenure authority stays the fixture's own engine store
    def opened(cls):
        held = real_open()                # its store is the one _room_tenures closes
        return SimpleNamespace(program=lambda handle, **kw: Room.over(meta.store, meta=meta).program(handle, **kw),
                               tenures=lambda handle, **kw: held.tenures(handle, **kw),
                               me=lambda **kw: {'ok': True, 'data': None},  # Dan's operator, not a Conductor.
                               store=held.store)
    monkeypatch.setattr(Room, 'open', classmethod(opened))
    return meta


def dan_seal(env, via, *extra):
    """Dan's own route (the App press, the CLI): oc_seal.run with its authority, its session stamp and its real lock."""
    parsed = env.args('--authority', "Dan: 'seal it'", *extra)
    parsed.via = via
    return env.guarded(parsed)


def test_u03_a_daily_seal_of_a_paused_done_quick_program_is_refused_under_the_lock(env, monkeypatch):
    """§6.5: discovery admits a done quick program; the automatic seal asks Program Core under that program's own seal
    lock, and a pause in force refuses it there (Paused: a conflict carrying the hold). Nothing is written — no seal
    note, no root pointer, no index line."""
    from test_engine_meta import C1, PAUSED, card
    paused(env)
    core_over(env, monkeypatch, claude=[card(C1, program=f'[ap:{CORE}]', title=f'[ap:{CORE}]-001 · Test',
                                              created=PAUSED - 3600)])
    assert oc_seal_status.parse_root(env.wf.nodes[env.root]['note'])['done_quick'] is True   # discovery admits it
    with pytest.raises(oc_seal.Paused) as held:
        asyncio.run(_daily(env))
    assert held.value.cls == 'conflict' and held.value.hold['since'] == PAUSED
    assert 'paused since' in held.value.message and 'not sealed by age' in held.value.message
    assert "Dan's own seal still works" in held.value.message
    assert env.wf.writes == [] and index() is None
    assert 'seal: null' in env.wf.nodes[env.root]['note']


async def _daily(env):
    """The daily archive's own seal: check_args, the seal's real per-program lock, then run_seal."""
    parsed = env.args('--authority', 'Dan, the daily archive [ap:XEDMKE]')
    parsed.via = 'daily'
    oc_seal.check_args(parsed)
    async with oc_seal.program_lock(parsed.core):
        return await oc_seal.run_seal(parsed, oc_seal.Reply('seal', parsed.core, 'daily', False),
                                      workflowy=env.wf)


def test_u03_the_daily_lock_recheck_refuses_a_pause_that_lands_after_discovery(env, monkeypatch):
    """§6.5: the pause is read again at the seal, under the lock, never carried from discovery: a program discovered
    unpaused (a done quick program, so admitted) whose root gains the block before the seal is refused, nothing
    written."""
    from test_engine_meta import C1, PAUSED, card
    core_over(env, monkeypatch, claude=[card(C1, program=f'[ap:{CORE}]', title=f'[ap:{CORE}]-001 · Test',
                                              created=PAUSED - 3600)])
    discovered = oc_seal_status.parse_root(env.wf.nodes[env.root]['note'])
    assert (discovered['done_quick'], discovered['pause']) == (True, None)                   # unpublished: admitted
    paused(env)                                                                              # the typed pause lands
    assert oc_seal_status.parse_root(env.wf.nodes[env.root]['note'])['pause'] is None         # never the note's
    import oc_meta
    assert oc_meta.open_meta().program(f'[ap:{CORE}]', fresh=True).status == 'paused'   # Program Core reads it now
    with pytest.raises(oc_seal.Paused):
        asyncio.run(_daily(env))
    assert env.wf.writes == [] and index() is None


def test_u03_a_daily_seal_of_a_paused_block_program_core_cannot_answer_for_is_refused(env, monkeypatch):
    """§5.4's fail-closed rule at the daily seal: a root holding a block whose pause Program Core cannot answer (the
    conftest fence: the live Meta is never opened) is refused, never sealed by age, nothing written."""
    paused(env)
    with pytest.raises(oc_seal.Paused) as held:
        asyncio.run(_daily(env))
    assert held.value.cls == 'conflict' and held.value.hold['since'] is None
    assert held.value.message.startswith(f'[ap:{CORE}]: paused as far as can be told: Program Core could not answer')
    assert 'not sealed by age' in held.value.message
    assert env.wf.writes == [] and index() is None


@pytest.mark.parametrize('via', ['app:desktop', 'manager'])
def test_u03_dans_own_seal_of_a_paused_program_is_admitted(env, capsys, monkeypatch, via):
    """§6.5: only the automatic route is pause-checked. The very same paused program the daily seal refuses (Paused,
    nothing written) is admitted through Dan's own seal — an App press, or the CLI's manager route (--via manager, which
    needs his authority) — and seals, which ends the pause."""
    from test_engine_meta import C1, PAUSED, card
    paused(env)
    core_over(env, monkeypatch, claude=[card(C1, program=f'[ap:{CORE}]', title=f'[ap:{CORE}]-001 · Test',
                                              created=PAUSED - 3600)])
    with pytest.raises(oc_seal.Paused):
        asyncio.run(_daily(env))
    assert env.wf.writes == [] and index() is None
    assert dan_seal(env, via) == 0
    r = reply(capsys)
    assert (r['ok'], r['result'], r['via']) == (True, 'sealed', via)
    assert 'capture' in r['writes'] and index() is not None and index()['seal'] == r['seal']


def test_u03_a_daily_seal_of_a_program_with_no_typed_pause_never_asks_program_core(env, monkeypatch):
    """§5.4: a migrated store with no pause row asks nothing of Program Core's pause; the automatic seal seals exactly
    as before, the opener patched to fail if it is reached at all. The same program with a typed pause is refused
    instead (the check that is not reached here)."""
    import oc_meta
    paused(env)
    with pytest.raises(oc_seal.Paused):
        asyncio.run(_daily(env))
    assert env.wf.writes == [] and index() is None
    unpaused(env)                                                     # the row gone: nothing to ask
    monkeypatch.setattr(oc_meta, 'open_meta', lambda **_: pytest.fail('Program Core must not be asked'))
    assert asyncio.run(_daily(env)) == 0
    assert index() is not None and env.wf.writes


def test_quiet_verdict_treats_not_offered_non_blocking_and_antigravity_silent_as_blocker():
    from types import SimpleNamespace
    from engine.meta.views import coverage_entry

    ok = coverage_entry('ok', fresh=True)
    view_not_offered = SimpleNamespace(coverage={
        'claude': ok, 'opencode': ok, 'workflowy': ok,
        'antigravity': coverage_entry('not_offered', why='host predates antigravity_feed'),
        'linked': coverage_entry('ok'),
    })
    clear, _notes, blockers = oc_seal.quiet_verdict([], view_not_offered, {})
    assert clear is True and blockers == []

    view_agy_silent = SimpleNamespace(coverage={
        'claude': ok, 'opencode': ok, 'workflowy': ok,
        'antigravity': coverage_entry('silent', why='SeatError'),
        'linked': coverage_entry('ok'),
    })
    clear2, _notes2, blockers2 = oc_seal.quiet_verdict([], view_agy_silent, {})
    assert clear2 is False and any('Antigravity (native seats)' in b for b in blockers2)


def test_unsealed_text_caps_finished_and_keeps_actionable_groups_and_all_flag(env, capsys, monkeypatch):
    def row(core, word, *, archived=False, finish=False, title=None):
        return {'core': core, 'root': f'[ap:{core}]', 'title': title or f'Title {core}',
                'word': word, 'archived': archived, 'finish': finish}

    programs = [
        row('RUN001', oc_seal_status.RUNNING),
        row('PAU001', oc_seal_status.PAUSED),
        row('FINPTR', oc_seal_status.FINISHED, archived=True, finish=True),
        row('FINLIV', oc_seal_status.FINISHED, archived=False),
        *(row(f'OLD{i:03d}', oc_seal_status.FINISHED, archived=True) for i in range(25)),
    ]
    cards = {f'OLD{i:03d}': {'result': {'at': 100.0 + i}} for i in range(25)}
    cards['OLD000'] = {'result': {'at': 10.0}}

    async def listing(wf, under, seals_dock=None):
        return {'schema': 1, 'action': 'list', 'ok': True, 'as_of': 1, 'programs': programs, 'warnings': []}

    monkeypatch.setattr(oc_seal.oc_seal_status, 'unsealed', listing)
    import program_cards
    monkeypatch.setattr(program_cards.ProgramCards, 'all', lambda self, cores=None: cards)

    assert env.guarded(oc_seal.parser().parse_args(['--unsealed'])) == 0
    compact = capsys.readouterr().out
    assert 'Unsealed programs: 29 (Running 1 · Paused 1 · Finished 27)' in compact
    assert '[ap:RUN001]' in compact and '[ap:PAU001]' in compact
    assert '[ap:FINPTR]' in compact and '· Finish' in compact
    assert '[ap:FINLIV]' in compact
    assert '[ap:OLD024]' in compact    # newest archived comes before OLD000
    assert '[ap:OLD000]' not in compact
    assert '+7 more finished · --all' in compact

    assert env.guarded(oc_seal.parser().parse_args(['--unsealed', '--all'])) == 0
    full = capsys.readouterr().out
    assert '[ap:OLD000]' in full and 'more finished · --all' not in full

    assert env.guarded(oc_seal.parser().parse_args(['--unsealed', '--json'])) == 0
    data = json.loads(capsys.readouterr().out)
    assert data['ok'] is True and len(data['programs']) == 29


def test_app_account_writes_typed_owed_items_as_owner_and_text():
    card = {'purpose': {'text': 'Why'}, 'result': {'text': 'Done', 'state': 'done'},
            'owed': {'items': [{'owed_id': 'o1', 'text': 'Reload the App', 'owners': ['dan']}]}}
    text = oc_seal.app_account({'kind': 'quick', 'quick_state': {'state': 'done'}}, card, 'completed', True, False)
    assert '**Card Owed:** Dan: Reload the App' in text and 'owed_id' not in text
