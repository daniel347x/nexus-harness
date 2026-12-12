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


@pytest.fixture(autouse=True)
def isolated_engine(tmp_path_factory, monkeypatch):
    """The seal records live in the engine store: keep every scan off the live one and past both cutover gates."""
    engine = tmp_path_factory.mktemp("engine")
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine))
    from engine.store import Store
    import engine.prog as prog
    with Store.open() as store:
        prog.ensure(store)
        prog.ProgRecords(store).mark_migrated()
        prog.ProgRecords(store).mark_engine_typed_migrated()


@pytest.fixture
def engine():
    """This test's own handle on the isolated engine store (the typed pause authority the scan probes)."""
    from engine.store import Store
    store = Store.open()
    yield store
    store.close()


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


def room_policies(monkeypatch, answers):
    """Room's policy answers by handle: the one kind/policy authority the scan reads (P6), no store."""
    from engine.room import Room
    from types import SimpleNamespace
    monkeypatch.setattr(Room, 'open', classmethod(lambda cls: SimpleNamespace(
        policy=lambda handle, **kw: {"ok": True, "data": answers.get(handle, {"kind": "full", "policy": None})},
        store=SimpleNamespace(close=lambda: None))))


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


def test_scan_words_archived_flag_and_escaped_notes(monkeypatch):
    quick = {'kind': 'quick', 'policy': {'profile': 'quick', 'job': '[ap:JOB001]'}}
    room_policies(monkeypatch, {'[ap:DONE01]': quick, '[ap:HALT01]': quick, '[ap:RUN001]': quick,
                                '[ap:LEGACY]': quick, '[ap:FULL01]': {'kind': 'full', 'policy': None}})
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


@pytest.mark.parametrize("outcome,problems,expected", [
    ("completed", [], "sealed"), ("stopped", [], "sealed"), (None, [], "open"),
    (None, ["The seal pointer could not be read."], "unknown"),
])
def test_sealed_now_reads_the_state_not_the_pointer(monkeypatch, outcome, problems, expected):
    """LG-17: Room alone owns the current seal outcome; old supplied notes are not another authority."""
    from engine.room import Room
    from types import SimpleNamespace
    calls = []
    def program(handle, **kwargs):
        calls.append((handle, kwargs))
        return {"ok": True, "error": None, "coverage": {"workflowy": "ok"},
                "data": {"lifecycle": {"sealed": outcome, "seal": "[ap:SEALED]", "problems": problems},
                         "pause": {"in_force": False}}}
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: SimpleNamespace(
        program=program, store=SimpleNamespace(close=lambda: None))))
    async def no_second_reader(*args):
        raise AssertionError("The caller must not reread a seal pointer.")
    assert asyncio.run(st.sealed_now('AAA001', quick_root(seal='[ap:OLDOLD]'), no_second_reader))[0] == expected
    assert calls == [("[ap:AAA001]", {"fresh": True})]


def test_sealed_now_real_room_unknown_coverage_when_workflowy_is_unreachable(monkeypatch):
    """The real fresh Room answer can be ok=True with an error and a non-null UNKNOWN program."""
    from engine.room import Room
    from test_engine_meta import P, T0, meta_over
    from types import SimpleNamespace
    meta = meta_over(silent=("records",))
    room = Room.over(meta.store, meta=meta, clock=lambda: T0)
    try:
        answer = room.program(P, fresh=True)
        assert answer["ok"] is True
        assert answer["error"]["code"] == "unknown_coverage"
        assert answer["coverage"]["workflowy"] == "silent"
        assert answer["data"]["status"] == "UNKNOWN"
        assert answer["data"]["lifecycle"]["sealed"] is None
        monkeypatch.setattr(Room, "open", classmethod(lambda cls: SimpleNamespace(
            program=room.program, store=SimpleNamespace(close=lambda: None))))
        state, why = asyncio.run(st.sealed_now(P[4:-1], None, None))
        assert state == "unknown"
        assert "Workflowy" in why or "coverage" in why
    finally:
        meta.store.close()


@pytest.mark.parametrize("patch", [
    {"ok": False},
    {"error": {"code": "unknown_coverage", "message": "Workflowy coverage is unreadable"}},
    {"data": {"status": "UNKNOWN", "lifecycle": {"sealed": None, "problems": []}, "pause": {}}},
    *({"coverage": {"workflowy": value}} for value in ("silent", "stale", "unknown", "not_offered")),
])
def test_sealed_now_rejects_each_unreadable_room_signal(monkeypatch, patch):
    from engine.room import Room
    from types import SimpleNamespace
    answer = {"ok": True, "error": None, "coverage": {"workflowy": "ok"},
              "data": {"status": "done", "lifecycle": {"sealed": None, "problems": []}, "pause": {}}, **patch}
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: SimpleNamespace(
        program=lambda *a, **kw: answer, store=SimpleNamespace(close=lambda: None))))
    assert asyncio.run(st.sealed_now("PROG01", None, None))[0] == "unknown"


def test_sealed_now_is_program_cores_lifecycle_over_the_index_and_the_pointers_note(monkeypatch):
    """Unread Room lifecycle cannot be replaced with a legacy index or caller note."""
    from engine.room import Room
    from types import SimpleNamespace
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: SimpleNamespace(
        program=lambda *a, **kw: {"data": None, "error": {"message": "The Room store is unreadable."}},
        store=SimpleNamespace(close=lambda: None))))
    oc_seal_ledger.append('BBB001', 1, '[ap:SEAL02]', 'oc_seal')
    answer = asyncio.run(st.sealed_now("BBB001", quick_root(), None))
    assert answer[0] == "unknown" and "unreadable" in answer[1]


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
    assert rules.program_status(None, turn_live=False, open_legs=False, quick_state='seeded') == 'running'
    assert (st.status_word(seeded, None, False), st.status_word(seeded, None, None)) == ('Stopped midway', 'Running')


def test_unsealed_listing_under_a_block_warns_about_the_seals_dock(monkeypatch):
    wf = Cache({'[ap:INSIDE]': ('i', quick_root('halted'), 'SESS250', True),
                '[ap:OUTSDE]': ('o', quick_root(), 'SESS300', False),
                'SESS250': ('Manager-Session-250', '', 'BLOCK', False), 'SESS300': ('s', '', 'ROOT', False),
                'BLOCK': ('Manager Sessions 200-299', '', 'ROOT', False), 'ROOT': ('r', '', None, False),
                'DOCK': ('🔒 Seals', '', 'BLOCK', False)})
    from engine.room import Room
    from types import SimpleNamespace
    monkeypatch.setattr(Room, 'open', classmethod(lambda cls: SimpleNamespace(
        programs=lambda **kw: {'ok': True, 'items': [
            {'program': '[ap:INSIDE]', 'turn_live': False, 'pause': {}},
            {'program': '[ap:OUTSDE]', 'turn_live': False, 'pause': {}}],
            'has_more': False, 'next_cursor': None},
        policy=lambda handle, **kw: {'ok': True, 'data': {'kind': 'quick', 'policy': {'profile': 'quick'}}},
        store=SimpleNamespace(close=lambda: None))))
    oc_seal_ledger.append('SEALD1', 1, None, 'oc_seal')
    data = asyncio.run(st.unsealed(wf, ['BLOCK'], seals_dock='DOCK'))
    assert [r['core'] for r in data['programs']] == ['INSIDE']
    assert data['programs'][0]['status'] == 'Halted' and data['programs'][0]['archived'] is True
    assert any('Seals of archived programs' in w for w in data['warnings'])
    assert not asyncio.run(st.unsealed(wf, ['SESS300'], seals_dock='DOCK'))['warnings']


def test_joined_unsealed_walks_every_room_page_and_uses_its_live_and_pause_dicts(monkeypatch):
    """The new inventory cannot fall back to local cards or the old Library discovery."""
    from types import SimpleNamespace
    from engine.meta import Meta
    from engine.room import Room
    from fixtures.w1_fixtures import T0, make_card1, make_meta_store
    programs = [{"handle": f"[ap:P{n:05d}]", "kind": "quick", "status": "done",
                 "records": {"card": {"state": "done", "at": T0 - 20}}, "version": n + 1}
                for n in range(106)]
    programs[0]["records"]["pause"] = {"paused_at": "2027-01-15T08:00:00Z", "by": "Dan"}
    store = make_meta_store(programs=programs,
        sessions=[make_card1("ses_sealscan1", program="[ap:P00001]", phase="running")])
    seal = {"state": "sealed", "outcome": "completed", "sealed_at": T0 * 1000}
    records = SimpleNamespace(seal=lambda handle: seal if handle == "[ap:P00105]" else None)
    room = Room.over(store, meta=Meta(store, feeds={"records": records}, clock=lambda: T0), clock=lambda: T0)
    close = store.close
    store.close = lambda: None
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: room))
    wf = Cache({p["handle"]: ("A program", quick_root(), None, False) for p in programs})
    try:
        answer = asyncio.run(st.unsealed(wf))
        rows = {r["core"]: r for r in answer["programs"]}
        assert len(rows) == 105 and "P00105" not in rows
        assert rows["P00000"]["status"] == st.PAUSED and not rows["P00000"]["accepts"]
        assert rows["P00001"]["status"] == st.RUNNING
        assert len(wf.calls) == 105
    finally:
        close()


def test_joined_unsealed_unreadable_room_preserves_the_failed_listing_envelope(tmp_path, monkeypatch):
    import io
    from contextlib import asynccontextmanager
    import oc_seal
    from engine.room import Room
    def unavailable(cls):
        raise OSError("The fixture Room store is unreadable.")
    monkeypatch.setattr(Room, "open", classmethod(unavailable))
    wf = Cache({})

    @asynccontextmanager
    async def connected():
        yield wf

    monkeypatch.setattr(oc_seal, "connected", connected)
    out = io.StringIO()
    assert asyncio.run(oc_seal.run_unsealed(oc_seal.parser().parse_args(["--unsealed", "--json"]), out)) == 1
    answer = json.loads(out.getvalue())
    assert answer["ok"] is False and answer["programs"] is None and answer["warnings"]
    assert wf.calls == [] and not list(tmp_path.iterdir())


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


def seed_typed_pause(store, **kw):
    """Dan's pause as the typed authority: ``prog_records(kind='pause')`` on this fixture's store, past both gates."""
    from engine.prog import ProgRecords
    from test_engine_meta import PAUSED
    ProgRecords.ensure(store)
    owner = ProgRecords(store, clock=lambda: PAUSED)
    owner.mark_migrated(at=PAUSED - 1)
    owner.mark_engine_typed_migrated(at=PAUSED)
    values = {"by": "Dan", "via": "app:desktop", "paused_at": PAUSED,
              "why": "coming back to it after the trial", **kw}
    return owner.set_pause('[ap:PROG01]', **values)


def clear_typed_pause(store):
    """Dan's unpause on the typed row: the record the scan's Program Core reads as ended."""
    from engine.prog import ProgRecords
    from test_engine_meta import PAUSED
    return ProgRecords(store, clock=lambda: PAUSED + 120).clear_pause(
        '[ap:PROG01]', by="Dan", via="app:desktop", unpaused_at=PAUSED + 60)


def core_over(monkeypatch, *, note, claude=(), card=None, indexed=True, store=None):
    """Supply the real Room projection over the isolated Meta fixture, with a non-owning store lifetime; a caller's
    own store (the isolated engine) keeps the typed pause authority and Program Core on the same bytes."""
    import oc_meta
    from engine.room import Room
    from engine.store import Store
    from types import SimpleNamespace
    from test_engine_meta import P, meta_indexed, meta_over
    engine = Store.open() if store is None else store
    build = meta_indexed if indexed else meta_over
    meta = build(roots={P: {'name': f'{P} ⚡ QUICK PROGRAM · Demo', 'note': note, 'registry': []}},
                 claude=list(claude), store=engine)
    if card is not None:
        meta.feeds['records'].cards[P] = card
    monkeypatch.setattr(oc_meta, 'open_meta', lambda **_: meta)
    def program(handle, **kwargs):
        return Room.over(meta.store, meta=oc_meta.open_meta()).program(handle, **kwargs)
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: SimpleNamespace(
        program=program, store=SimpleNamespace(close=lambda: None))))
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


def test_u03_parse_root_never_parses_a_pause_record():
    """§5.4 after the typed cutover: parse_root's `pause` key is always None. Dan's pause is SQLite's
    (ProgRecords.pause behind the engine_typed gate, `pause_hold`), so a note's block — even a doubled one — never
    reaches this reader and can never be read as unpaused either."""
    from test_engine_meta import pause_block
    for note in (quick_root('done'), FULL_ROOT, paused_root(), paused_root() + pause_block(), None, ''):
        assert st.parse_root(note)['pause'] is None


def test_u03_scan_reads_a_typed_pause_as_paused_and_never_accepts(engine, monkeypatch):
    """§5.5, FM-3: the root note holds NO pause block, SQLite holds Dan's pause, and the scan asks Program Core for it:
    Paused (never Finished), finished/accepts false, with since/by/via and the underlying status the same facts give
    unpaused. The same program with the pause lifted by Dan's unpause is Finished and accepts."""
    from test_engine_meta import C1, PAUSED, card
    seed_typed_pause(engine)
    core_over(monkeypatch, note=quick_root('done'), store=engine,
              claude=[card(C1, program='[ap:PROG01]', title='[ap:PROG01]-001 · Demo', created=PAUSED - 3600)])
    row = scan_one(Cache({'[ap:PROG01]': ('[ap:PROG01] ⚡ QUICK PROGRAM · Demo', quick_root('done'), None, False)}),
                   'PROG01', done_card())
    assert (row['word'], row['status'], row['finished'], row['accepts']) == ('Paused', 'Paused', False, False)
    assert (row['paused']['since'], row['paused']['by'], row['paused']['via']) == (PAUSED, 'Dan', 'app:desktop')
    assert row['paused']['in_force'] is True and row['paused']['underlying'] == 'done'
    clear_typed_pause(engine)
    calm = scan_one(Cache({'[ap:PROG01]': ('[ap:PROG01] ⚡ QUICK PROGRAM · Demo', quick_root('done'), None, False)}),
                    'PROG01', done_card())              # the same typed row, Dan's unpause recorded
    assert (calm['word'], calm['finished'], calm['accepts'], calm['paused']) == ('Finished', True, True, None)


def test_u03_scan_holds_a_typed_pause_as_status_unknown_when_program_core_cannot_answer(engine):
    """§5.4's fail-closed rule in the scan: a typed pause row whose Program Core cannot answer (the conftest fence: the
    live Meta is never opened) reads Status unknown, never Finished and never accepts, its paused field saying why."""
    seed_typed_pause(engine)
    row = scan_one(Cache({'[ap:PROG01]': ('[ap:PROG01] ⚡ QUICK PROGRAM · Demo', quick_root('done'), None, False)}),
                   'PROG01', done_card())
    assert (row['word'], row['status'], row['finished'], row['accepts']) == ('Status unknown', 'Status unknown',
                                                                            False, False)
    assert set(row['paused']) == {'unknown'} and 'Program Core could not answer' in row['paused']['unknown']


def test_u03_scan_of_a_program_with_no_typed_pause_never_asks_program_core(engine, monkeypatch):
    """§5.4: only a typed pause row (or an unreadable or unmigrated store) asks Program Core for the pause; every other
    row's paused field is None. The scan reads Room.policy for the kind (P6's one policy authority), never Room.program."""
    from engine.room import Room
    from types import SimpleNamespace
    monkeypatch.setattr(Room, 'open', classmethod(lambda cls: SimpleNamespace(
        policy=lambda handle, **kw: {"ok": True, "data": {"kind": "full", "policy": None}},
        program=lambda handle, **kw: pytest.fail('Program Core must not be asked with no typed pause row'),
        store=SimpleNamespace(close=lambda: None))))
    wf = Cache({'[ap:FULL01]': ('f', FULL_ROOT, None, False)})
    row = asyncio.run(st.scan(['FULL01'], wf, cards={'FULL01': done_card()}, latest={}))[0]
    assert (row['status'], row['finished'], row['accepts'], row['paused']) == ('Finished', True, True, None)


def test_u03_pause_hold_answers_none_without_a_typed_pause_and_never_asks(engine, monkeypatch):
    """§5.4: a readable, migrated store with no pause row is None and Program Core is not asked — whatever the note
    says, a block included (the note is not the authority)."""
    from engine.room import Room
    monkeypatch.setattr(Room, 'open', classmethod(lambda cls: pytest.fail('Room must not be asked')))
    for note in (quick_root('running'), FULL_ROOT, paused_root(), None, ''):
        assert asyncio.run(st.pause_hold('PROG01', note)) is None


def test_u03_pause_hold_fails_closed_on_an_unmigrated_store(tmp_path, monkeypatch):
    """§5.4: a store past mark_migrated but before the engine_typed cutover is UNKNOWN ("paused as far as can be
    told"), never None read as unpaused."""
    from engine.prog import ProgRecords
    from engine.store import Store
    from test_engine_meta import PAUSED
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'unmigrated'))
    store = Store.open()
    try:
        ProgRecords.ensure(store)
        ProgRecords(store, clock=lambda: PAUSED).mark_migrated(at=PAUSED - 1)
        held = asyncio.run(st.pause_hold('PROG01', paused_root()))
        wf = Cache({'[ap:PROG01]': ('[ap:PROG01] ⚡ QUICK PROGRAM · Demo', quick_root('done'), None, False)})
        row = scan_one(wf, 'PROG01', done_card())
    finally:
        store.close()
    assert held is not None and held['confirmed'] is False and held['since'] is None
    assert held['why'].startswith('paused as far as can be told: ')
    assert 'engine_typed cutover pending' in held['why']
    assert row['word'] == 'Status unknown' and 'engine_typed cutover pending' in row['paused']['unknown']


def test_u03_pause_hold_fails_closed_when_the_engine_store_is_unreadable(tmp_path, monkeypatch):
    """§5.4: a corrupt engine.sqlite3 is UNKNOWN, never a silent None."""
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'broken'))
    path = tmp_path / 'broken' / 'engine.sqlite3'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'not a sqlite database')
    held = asyncio.run(st.pause_hold('PROG01', paused_root()))
    assert held is not None and held['confirmed'] is False
    assert held['why'].startswith('paused as far as can be told: engine store unreadable (')


def test_u03_pause_hold_confirms_a_typed_pause_and_counts_no_answer_as_in_force(engine, monkeypatch):
    """§5.4: a typed pause row asks Program Core fresh: in force → since and 'paused since …'; Dan's unpause on the
    record → None; a view that reads no pause DESPITE the row → a pause counted in force, in the typed store's words;
    Program Core that cannot answer at all → a pause counted in force."""
    import oc_meta
    from engine.store import Store
    from test_engine_meta import PAUSED
    seed_typed_pause(engine)
    core_over(monkeypatch, note=quick_root('done'), store=engine, indexed=False)
    held = asyncio.run(st.pause_hold('PROG01', quick_root('done')))
    assert held['since'] == PAUSED and held['confirmed'] is True and held['by'] == 'Dan'
    assert held['why'].startswith('paused since ')
    clear_typed_pause(engine)
    assert asyncio.run(st.pause_hold('PROG01', quick_root('done'))) is None
    seed_typed_pause(engine)
    # the typed row is on the probed store, but this caller's Program Core reads an unmigrated one: it sees no pause
    other = Store.memory()
    core_over(monkeypatch, note=quick_root('done'), store=other, indexed=False)
    told = asyncio.run(st.pause_hold('PROG01', quick_root('done')))
    assert told == {'since': None, 'by': None, 'confirmed': False,
                    'why': 'paused as far as can be told: Program Core read no pause despite a typed pause row in SQLite'}

    def refuse(**_):
        raise RuntimeError('the live Meta is never opened')
    monkeypatch.setattr(oc_meta, 'open_meta', refuse)
    down = asyncio.run(st.pause_hold('PROG01', quick_root('done')))
    assert down['since'] is None and down['why'].startswith('paused as far as can be told: Program Core could not '
                                                            'answer (RuntimeError')



def seed_mark_store(when=0.0):
    """This test's own migrated engine mark store (W5-A): the session stars session_star_counts now answers
    from. Fixture admission records migrated_at through the engine's own test hook; production still
    admits only the one-time import."""
    from engine.mark import MarkStore, schema
    from engine.store import Store
    with Store.open() as store:
        schema.ensure(store)
        return MarkStore(store, clock=lambda: when).mark_migrated_for_test(ts=when)


def test_accepts_and_session_star_counts(monkeypatch):
    seed_mark_store()                    # session_star_counts reads the engine mark store (W5-A)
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
        ('claude:cc-00000000-0000-0000-0000-000000000002', 'FULL01'),
        ('opencode:ses_0123456789abcdefghijklmnop', 'OTHER1')))   # a canonical mark subject: real ids are long
    monkeypatch.setattr(oc_history, 'open_archive', lambda path, readonly=False: con)
    SessionPins().set('session:claude:cc-00000000-0000-0000-0000-000000000001')
    SessionPins().set('session:opencode:ses_0123456789abcdefghijklmnop')
    assert st.session_star_counts(['FULL01']) == {'FULL01': 1}
