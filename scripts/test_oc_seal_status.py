"""The shared status scan: cached root reads (archived roots answered), unescaped notes, one status word."""
import asyncio
import json
import pytest

import oc_seal_ledger
import oc_seal_status as st


def quick_root(state='done', seal=None, escaped=False):
    q = '&quot;' if escaped else '"'
    return ('```yaml\nprogram_interface:\n  schema_version: 1\n'
            f'  seal: {q + seal + q if seal else "null"}\n  sessions: []\n```\n'
            f'\n```yaml\npolicy:\n  profile: quick\n  job: {q}[ap:JOB001]{q}\n\nquick_state:\n  state: {state}\n```\n')


FULL_ROOT = '```yaml\nprogram_interface:\n  schema_version: 1\n  seal: null\n  sessions: []\n```\n'


@pytest.mark.parametrize("shape, done, problem", [
    ("ordinary", True, None), ("escaped", True, None), ("minimum legacy", True, None),
    ("missing", False, "missing program_interface"), ("malformed", False, "program_interface does not parse"),
    ("running", False, "not a done quick"), ("promoted", False, "not a done quick"),
])
def test_shared_done_quick_reading(shape, done, problem):
    note = quick_root(state="running" if shape == "running" else "done", escaped=shape == "escaped")
    policy = note[note.index("```yaml\npolicy:"):]
    if shape == "missing":
        note = policy
    elif shape == "malformed":
        note = "```yaml\nprogram_interface: [broken\n```\n" + policy
    elif shape == "minimum legacy":
        note = "```yaml\nprogram_interface: {}\n```\n" + policy
    elif shape == "promoted":
        note = "Promoted to the full procedure. INIT [ap:QE4RXD] governs.\n" + note
    parsed = st.parse_root(note)
    assert parsed["done_quick"] is done
    assert parsed["quick_error"] is None if problem is None else problem in parsed["quick_error"]


class Cache:
    """node.scry depth 0 and node.read over a dict: {handle: (name, note, parent, archived)}."""

    def __init__(self, nodes):
        self.nodes, self.calls = nodes, []

    async def call(self, family, verb, params):
        assert (family, verb) == ('node', 'scry') and params['depth'] == 0 and 'include_archives' not in params
        handle = params['root_handle']
        self.calls.append(handle)
        if handle not in self.nodes:
            return json.dumps({'success': False, 'error': {'message': f'{handle} did not resolve in Workflowy'}})
        name, note, parent, archived = self.nodes[handle]
        body = {'success': True, 'root': {'id': handle, 'name': name, 'note': note, 'parent_id': parent}}
        if archived:
            body['archived'] = [{'handle': handle}]
        return json.dumps(body)

    async def read_note(self, handle):
        if handle not in self.nodes:
            raise RuntimeError('did not resolve')
        return self.nodes[handle][0], self.nodes[handle][1]


def test_scan_words_archived_flag_and_escaped_notes():
    wf = Cache({'[ap:DONE01]': ('[ap:DONE01] ⚡ QUICK PROGRAM · Done one', quick_root(escaped=True), 'S1', True),
                '[ap:HALT01]': ('h', quick_root('halted'), 'S1', False),
                '[ap:RUN001]': ('r', quick_root('running'), 'S1', False),
                '[ap:FULL01]': ('f', FULL_ROOT, 'S1', False),
                '[ap:LEGACY]': ('l', quick_root(seal='[ap:FGYGHG]', escaped=True), 'S1', True)})
    cores = ['DONE01', 'HALT01', 'RUN001', 'FULL01', 'GONE01', 'LEGACY']
    rows = {r['core']: r for r in asyncio.run(st.scan(cores, wf, live={'RUN001': False}, latest={}))}
    assert (rows['DONE01']['status'], rows['DONE01']['finished'], rows['DONE01']['archived']) == ('Finished', True, True)
    assert rows['HALT01']['status'] == 'Halted' and rows['RUN001']['status'] == 'Stopped midway'
    assert rows['FULL01']['status'] == 'No result recorded' and rows['GONE01']['status'] == 'Root unreadable'
    assert rows['LEGACY']['status'] == st.POINTER_NO_LINE and rows['LEGACY']['finish'] is True
    assert rows['LEGACY']['pointer'] == '[ap:FGYGHG]'


def test_card_result_and_live_evidence_join():
    wf = Cache({'[ap:FULL01]': ('f', FULL_ROOT, None, False)})
    card = {'title': 'Card title', 'result': {'state': 'done', 'at': 10}, 'owed': {'items': ['Dan: look']}}
    row = asyncio.run(st.scan(['FULL01'], wf, cards={'FULL01': card}, latest={}))[0]
    assert (row['status'], row['title'], row['owed']) == ('Finished', 'Card title', ['Dan: look'])
    resumed = {**card, 'resumed_at': 20}
    assert asyncio.run(st.scan(['FULL01'], wf, cards={'FULL01': resumed}, latest={}))[0]['status'] == 'No result recorded'
    assert asyncio.run(st.scan(['FULL01'], wf, live={'FULL01': True}, latest={}))[0]['status'] == 'Running'


def test_seal_notes_ok_missing_lost_and_archived():
    seal = '```yaml\nprogram_seal:\n  state: sealed\n```'
    wf = Cache({'[ap:LIVE01]': ('l', quick_root(), None, False), '[ap:ARCH01]': ('a', quick_root(), None, True),
                '[ap:OKOK01]': ('l', quick_root(), None, False), '[ap:SEALOK]': ('s', seal, None, True)})
    entries = {'LIVE01': {'seal': '[ap:NOPE01]'}, 'ARCH01': {'seal': '[ap:NOPE02]'}, 'OKOK01': {'seal': '[ap:SEALOK]'}}
    rows = {r['core']: r for r in asyncio.run(st.seal_notes(entries, wf))}
    assert rows['LIVE01']['state'] == 'missing' and rows['ARCH01']['state'] == 'lost'
    assert rows['OKOK01']['state'] == 'ok' and rows['OKOK01']['note_archived'] is True


def test_sealed_now_reads_the_state_not_the_pointer():
    wf = Cache({'[ap:SEALED]': ('s', '```yaml\nprogram_seal:\n  state: sealed\n```', None, False),
                '[ap:REOPEN]': ('s', '```yaml\nprogram_seal:\n  state: reopened\n```', None, False)})
    run = lambda core, note: asyncio.run(st.sealed_now(core, note, wf.read_note))  # noqa: E731
    assert run('AAA001', quick_root(seal='[ap:REOPEN]'))[0] == 'open'      # reopened: resume allowed
    assert run('AAA001', quick_root(seal='[ap:SEALED]', escaped=True))[0] == 'sealed'
    assert run('AAA001', quick_root(seal='[ap:MISSIN]'))[0] == 'unknown'
    assert run('AAA001', quick_root())[0] == 'open'
    oc_seal_ledger.append('AAA001', 1, '[ap:DOCK01]', 'oc_seal')                # Dock seal: index line, no pointer
    assert run('AAA001', quick_root())[0] == 'sealed'
    oc_seal_ledger.append('AAA001', 1, '[ap:DOCK01]', 'oc_seal', state='reopened')
    assert run('AAA001', quick_root(seal='[ap:REOPEN]'))[0] == 'open'


def test_sealed_now_is_program_cores_lifecycle_over_the_index_and_the_pointers_note():
    """R8 (e) of [ap:R8L9XH]: sealed_now decides through Program Core's lifecycle, never a rule of its own: an index
    line says sealed with no read; with no line, the note the root pointer names (by AP-ID or by UUID) is read once,
    and its state sealed reads sealed, its finalized outcome kept and the missing line a problem (a seal to finish)."""
    from engine.meta import rules
    uuid = '0f0e0d0c-0b0a-0908-0706-050403020100'
    stopped = '```yaml\nprogram_seal:\n  state: sealed\n  finalized:\n    outcome: stopped\n```'
    wf, reads = Cache({uuid: ('s', stopped, None, False)}), []

    async def read_note(handle):
        reads.append(handle)
        return await wf.read_note(handle)
    assert asyncio.run(st.sealed_now('BBB001', quick_root(seal=uuid), read_note))[0] == 'sealed' and reads == [uuid]
    life = rules.lifecycle(None, uuid, pointer_seal={'state': 'sealed', 'finalized': {'outcome': 'stopped'}})
    assert (life['sealed'], life['seal']) == ('stopped', uuid) and 'a seal to finish' in life['problems'][0]
    assert rules.lifecycle(None, uuid, pointer_seal={'state': 'reopened'}) == {
        'sealed': None, 'seal': None, 'sealed_at': None, 'seal_requested': None, 'problems': []}
    oc_seal_ledger.append('BBB001', 1, '[ap:SEAL02]', 'oc_seal')               # an index line decides: no read
    reads.clear()
    assert asyncio.run(st.sealed_now('BBB001', quick_root(seal=uuid), read_note)) == (
        'sealed', 'sealed completed in the seal index ([ap:SEAL02])') and reads == []


def test_the_scan_words_and_accepts_read_program_cores_one_reading():
    """R8 (e) of [ap:R8L9XH]: the card's verdict, the status word, the record's finished flag and accepts are Program
    Core's readings (card_verdict, program_status, auto_outcome) in the scan's words, never a copy: a done card owing
    nothing but a typed seal request is accepted; a resume supersedes its Result; a seeded quick program is running
    (Stopped midway once known not live)."""
    from engine.meta import rules
    card = {'result': {'state': 'done', 'at': 10}, 'owed': {'items': []},
            'seal_request': {'by': 'Conductor -001', 'at': 11, 'why': 'finished'}}
    wf = Cache({'[ap:FULL01]': ('f', FULL_ROOT, None, False)})
    row = asyncio.run(st.scan(['FULL01'], wf, cards={'FULL01': card}, latest={}))[0]
    assert (row['status'], row['accepts']) == ('Finished', True)
    assert rules.auto_outcome(rules.card_records(card)) == 'completed'
    assert st.card_verdict(card) == rules.card_verdict(rules.card_records(card)) == 'done'
    resumed = {**card, 'resumed_at': 20}
    assert st.card_verdict(resumed) is None and rules.result_now(rules.card_records(resumed)) is None
    assert not st.record_finished({'kind': 'full'}, resumed) and st.record_finished({'kind': 'full'}, card)
    seeded = st.parse_root(quick_root('seeded'))
    assert rules.program_status(None, open_work=False, quick_state='seeded') == 'running'
    assert (st.status_word(seeded, None, False), st.status_word(seeded, None, None)) == ('Stopped midway', 'Running')


def test_unsealed_listing_under_a_block_warns_about_the_seals_dock(monkeypatch):
    wf = Cache({'[ap:INSIDE]': ('i', quick_root('halted'), 'SESS250', True),
                '[ap:OUTSDE]': ('o', quick_root(), 'SESS300', False),
                'SESS250': ('Manager-Session-250', '', 'BLOCK', False), 'SESS300': ('s', '', 'ROOT', False),
                'BLOCK': ('Manager Sessions 200-299', '', 'ROOT', False), 'ROOT': ('r', '', None, False),
                'DOCK': ('🔒 Seals', '', 'BLOCK', False)})
    monkeypatch.setattr(st, 'known_cores', lambda: {'INSIDE', 'OUTSDE', 'SEALD1'})
    oc_seal_ledger.append('SEALD1', 1, None, 'oc_seal')
    data = asyncio.run(st.unsealed(wf, ['BLOCK'], seals_dock='DOCK'))
    assert [r['core'] for r in data['programs']] == ['INSIDE']
    assert data['programs'][0]['status'] == 'Halted' and data['programs'][0]['archived'] is True
    assert any('Seals of archived programs' in w for w in data['warnings'])
    assert not asyncio.run(st.unsealed(wf, ['SESS300'], seals_dock='DOCK'))['warnings']


def test_accepts_and_session_star_counts(monkeypatch):
    wf = Cache({'[ap:FULL01]': ('f', FULL_ROOT, None, False)})
    card = {'result': {'state': 'done', 'at': 1}, 'owed': {'items': []}}
    row = asyncio.run(st.scan(['FULL01'], wf, cards={'FULL01': card}, latest={}))[0]
    assert row['accepts'] is True
    owing = {**card, 'owed': {'items': ['Dan: look']}}
    assert asyncio.run(st.scan(['FULL01'], wf, cards={'FULL01': owing}, latest={}))[0]['accepts'] is False
    import sqlite3
    import oc_history
    from oc_pins import SessionPins
    con = sqlite3.connect(':memory:')
    con.execute('CREATE TABLE sessions (key TEXT, program_core TEXT)')
    con.executemany('INSERT INTO sessions VALUES (?, ?)', (
        ('claude:cc-00000000-0000-0000-0000-000000000001', 'FULL01'),
        ('claude:cc-00000000-0000-0000-0000-000000000002', 'FULL01'), ('opencode:ses_abc', 'OTHER1')))
    monkeypatch.setattr(oc_history, 'open_archive', lambda path, readonly=False: con)
    SessionPins().set('session:claude:cc-00000000-0000-0000-0000-000000000001')
    SessionPins().set('session:opencode:ses_abc')
    assert st.session_star_counts(['FULL01']) == {'FULL01': 1}
