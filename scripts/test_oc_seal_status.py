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
            return json.dumps({'success': False, 'error': {'code': 'not_found',
                               'message': f'{handle} did not resolve in Workflowy'}})
        name, note, parent, archived = self.nodes[handle]
        body = {'success': True, 'root': {'id': handle, 'name': name, 'note': note, 'parent_id': parent}}
        if archived:
            body['archived'] = [{'handle': handle}]
        return json.dumps(body)

    async def read_note(self, handle):
        if handle not in self.nodes:
            from workflowy_invocation import WorkflowyToolError
            raise WorkflowyToolError('did not resolve', error={'code': 'not_found', 'message': 'did not resolve'})
        return self.nodes[handle][0], self.nodes[handle][1]


def test_classify_error_uses_typed_not_found_not_prose():
    from workflowy_invocation import WorkflowyToolError
    assert st.classify_error({'success': False, 'error': {'code': 'not_found', 'message': 'absent'}}) == 'unreadable'
    assert st.classify_error(WorkflowyToolError('x', error={'code': 'not_found', 'message': 'x'})) == 'unreadable'
    assert st.classify_error({'success': False, 'error': {'code': 'operation_failed',
                                                          'message': 'handle did not resolve'}}) == 'transient'
    assert st.classify_error('handle did not resolve') == 'transient'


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


# --------------------------------------------------- U03: Dan's pause in the scan, its words and pause_hold (§5.4, §5.5)


def paused_root(state='done', **kw):
    from test_engine_meta import pause_block
    return quick_root(state) + pause_block(**kw)


def done_card():
    return {'title': 'Card', 'result': {'state': 'done', 'at': 10, 'text': 'did it'}, 'owed': {'items': []}}


def in_force():
    from test_engine_meta import PAUSED
    return {'in_force': True, 'since': PAUSED, 'by': 'Dan', 'via': 'app:desktop', 'why': 'the trial',
            'ref': None, 'ended': None}


def ended_by_unpause():
    from test_engine_meta import PAUSED
    return {'in_force': False, 'since': PAUSED, 'by': 'Dan', 'via': 'app:desktop', 'why': 'the trial', 'ref': None,
            'ended': {'by': 'unpause', 'at': PAUSED + 60}}


def core_over(monkeypatch, *, note, claude=(), card=None, indexed=True):
    """The real Program Core (Meta) over one root holding this note (test_engine_meta's in-memory adapters), handed to
    the readers through oc_meta.open_meta, which the conftest fence refuses. ``card``: the 📇 card the root's records
    read (a resume stamp among them)."""
    import oc_meta
    from test_engine_meta import P, meta_indexed, meta_over
    build = meta_indexed if indexed else meta_over
    meta = build(roots={P: {'name': f'{P} ⚡ QUICK PROGRAM · Demo', 'note': note, 'registry': []}}, claude=list(claude))
    if card is not None:
        meta.feeds['records'].cards[P] = card
    monkeypatch.setattr(oc_meta, 'open_meta', lambda **_: meta)
    return meta


def scan_one(wf, core, card=None):
    return asyncio.run(st.scan([core], wf, cards={core: card} if card else None, latest={}))[0]


def test_u03_status_word_reads_program_cores_pause_first_and_without_one_is_unchanged():
    """§5.5: Program Core's pause in the scan's words: in force → Paused for a quick and a full program alike (beating
    live work and a done card); a pause it cannot read → Status unknown; no pause → exactly the word before U03."""
    quick, full = st.parse_root(quick_root('done')), st.parse_root(FULL_ROOT)
    for parsed in (quick, full):
        assert st.status_word(parsed, done_card(), False) == 'Finished'
        assert st.status_word(parsed, done_card(), False, pause=None) == 'Finished'
        assert st.status_word(parsed, done_card(), True, pause=in_force()) == 'Paused'
        assert st.status_word(parsed, done_card(), False, pause=in_force()) == 'Paused'
        assert st.status_word(parsed, done_card(), False, pause={'unknown': 'its program_pause block is doubled '
                                                                           '(2 blocks)'}) == 'Status unknown'
        assert st.status_word(parsed, done_card(), False, pause=ended_by_unpause()) == 'Finished'


def test_u03_record_finished_is_false_for_a_paused_done_card_and_true_without():
    """§5.5, A1: the record never says finished while Dan's pause holds it (a done card, a done quick_state), so a
    resume's outcome rule can never read it finished; without a pause, or once the pause ended, the same record does."""
    from test_engine_meta import PAUSED
    for parsed in (st.parse_root(quick_root('done')), st.parse_root(FULL_ROOT)):
        assert st.record_finished(parsed, done_card()) is True
        assert st.record_finished(parsed, done_card(), None) is True
        assert st.record_finished(parsed, done_card(), in_force()) is False
        assert st.record_finished(parsed, done_card(), {'unknown': 'its program_pause block is doubled (2 blocks)'}) is False
        assert st.record_finished(parsed, done_card(), ended_by_unpause()) is True
        assert st.record_finished(parsed, done_card(), {'in_force': False, 'since': PAUSED, 'ended':
                                                        {'by': 'seal', 'at': PAUSED + 5}}) is True


def test_u03_parse_root_exposes_dans_pause_record_and_none_with_no_block():
    """§5.4: parse_root only says whether the root holds a block: the record as written, so a caller knows to ask
    Program Core; None with no block; a block it cannot read is a dict (a problem), never None read as unpaused."""
    from test_engine_meta import pause_record
    assert st.parse_root(quick_root('done'))['pause'] is None and st.parse_root(FULL_ROOT)['pause'] is None
    assert st.parse_root(None)['pause'] is None and st.parse_root('')['pause'] is None
    record = st.parse_root(paused_root())['pause']
    assert record == pause_record()
    assert (record['by'], record['via'], record['paused_at']) == ('Dan', 'app:desktop', record['paused_at'])
    from test_engine_meta import pause_block
    doubled = st.parse_root(paused_root() + pause_block())['pause']
    assert set(doubled) == {'problem'} and 'is doubled' in doubled['problem']


def test_u03_scan_of_a_paused_root_reads_paused_and_never_accepts(monkeypatch):
    """§5.5: a root holding the block asks Program Core's index; its pause in force makes the word and status Paused
    (never Finished) and finished/accepts false, with the pause's since/by/via and the underlying status the same facts
    give unpaused. The same root without a block is Finished and accepts (it would seal completed otherwise)."""
    from test_engine_meta import C1, PAUSED, card
    note = paused_root()
    core_over(monkeypatch, note=note, claude=[card(C1, program='[ap:PROG01]', title='[ap:PROG01]-001 · Demo',
                                                   created=PAUSED - 3600)])
    row = scan_one(Cache({'[ap:PROG01]': ('[ap:PROG01] ⚡ QUICK PROGRAM · Demo', note, None, False)}), 'PROG01',
                   done_card())
    assert (row['word'], row['status'], row['finished'], row['accepts']) == ('Paused', 'Paused', False, False)
    assert (row['paused']['since'], row['paused']['by'], row['paused']['via']) == (PAUSED, 'Dan', 'app:desktop')
    assert row['paused']['in_force'] is True and row['paused']['underlying'] == 'done'
    calm = scan_one(Cache({'[ap:PROG01]': ('[ap:PROG01] ⚡ QUICK PROGRAM · Demo', quick_root('done'), None, False)}),
                    'PROG01', done_card())              # no block: Program Core is not asked, the word as before
    assert (calm['word'], calm['finished'], calm['accepts'], calm['paused']) == ('Finished', True, True, None)


def test_u03_scan_holds_a_paused_root_as_status_unknown_when_program_core_cannot_answer():
    """§5.4's fail-closed rule in the scan: a root holding a block whose Program Core cannot answer (the conftest fence:
    the live Meta is never opened) reads Status unknown, never Finished and never accepts, its paused field saying why."""
    row = scan_one(Cache({'[ap:PROG01]': ('[ap:PROG01] ⚡ QUICK PROGRAM · Demo', paused_root(), None, False)}),
                   'PROG01', done_card())
    assert (row['word'], row['status'], row['finished'], row['accepts']) == ('Status unknown', 'Status unknown',
                                                                            False, False)
    assert set(row['paused']) == {'unknown'} and 'Program Core could not answer' in row['paused']['unknown']


def test_u03_scan_of_a_root_without_a_block_never_asks_program_core(monkeypatch):
    """§5.4: only a root holding a pause block asks Program Core; every other row is read exactly as before, its paused
    field None, and the opener is never reached (patched to fail if it is)."""
    import oc_meta
    monkeypatch.setattr(oc_meta, 'open_meta', lambda **_: pytest.fail('Program Core must not be asked'))
    wf = Cache({'[ap:FULL01]': ('f', FULL_ROOT, None, False)})
    row = asyncio.run(st.scan(['FULL01'], wf, cards={'FULL01': done_card()}, latest={}))[0]
    assert (row['status'], row['finished'], row['accepts'], row['paused']) == ('Finished', True, True, None)


def test_u03_pause_hold_asks_nothing_without_a_block(monkeypatch):
    """§5.4: pause_hold's first answer: a root whose note holds no pause block is None and Program Core is not asked."""
    import oc_meta
    monkeypatch.setattr(oc_meta, 'open_meta', lambda **_: pytest.fail('Program Core must not be asked'))
    for note in (quick_root('running'), FULL_ROOT, None, ''):
        assert asyncio.run(st.pause_hold('PROG01', note)) is None


def test_u03_pause_hold_reads_program_core_fresh_and_counts_no_answer_as_in_force(monkeypatch):
    """§5.4: with a block, pause_hold asks Program Core fresh: in force → since and 'paused since …'; ended by the
    unpause the record holds, or by a resume (the 📇 card's stamp) → None; no answer, an unknown pause, or a view that
    reads no pause in a root holding one → a pause counted in force, since None ('paused as far as can be told')."""
    import oc_meta
    from test_engine_meta import PAUSED, pause_block
    note = paused_root()
    core_over(monkeypatch, note=note, indexed=False)
    held = asyncio.run(st.pause_hold('PROG01', note))
    assert held['since'] == PAUSED and held['confirmed'] is True and held['by'] == 'Dan'
    assert held['why'].startswith('paused since ')
    lifted = paused_root(lifted=PAUSED + 60)
    core_over(monkeypatch, note=lifted, indexed=False)
    assert asyncio.run(st.pause_hold('PROG01', lifted)) is None
    meta = core_over(monkeypatch, note=note, indexed=False)
    meta.feeds['records'].cards['[ap:PROG01]'] = {'owed': {'items': []}, 'resumed_at': PAUSED + 30}
    assert asyncio.run(st.pause_hold('PROG01', note)) is None
    core_over(monkeypatch, note=quick_root('done'), indexed=False)         # its read did not see the block
    told = asyncio.run(st.pause_hold('PROG01', note))
    assert told == {'since': None, 'by': None, 'confirmed': False,
                    'why': 'paused as far as can be told: Program Core read no pause in a root that holds one'}
    doubled = paused_root() + pause_block()
    core_over(monkeypatch, note=doubled, indexed=False)
    unknown = asyncio.run(st.pause_hold('PROG01', doubled))
    assert unknown['since'] is None and unknown['why'].startswith('paused as far as can be told: its pause block is '
                                                                  'doubled (2 blocks)')

    def refuse(**_):
        raise RuntimeError('the live Meta is never opened')
    monkeypatch.setattr(oc_meta, 'open_meta', refuse)
    down = asyncio.run(st.pause_hold('PROG01', note))
    assert down['since'] is None and down['why'].startswith('paused as far as can be told: Program Core could not '
                                                            'answer (RuntimeError')


def test_accepts_and_session_star_counts(monkeypatch):
    wf = Cache({'[ap:FULL01]': ('f', FULL_ROOT, None, False)})
    card = {'result': {'state': 'done', 'at': 1}, 'owed': {'items': []}}
    row = asyncio.run(st.scan(['FULL01'], wf, cards={'FULL01': card}, latest={}))[0]
    assert row['accepts'] is True
    assert st.marked_quick('```yaml\npolicy: {profile: quick}\nquick_state:\n  bad: "\\w"\n```\n') is True
    assert st.marked_quick('Plain prose mentioning\nprofile: quick\noutside any YAML fence.\n') is False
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
