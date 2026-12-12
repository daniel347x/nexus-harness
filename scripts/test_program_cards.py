"""Offline contract tests: no daemon, host, browser or live program mutations."""
import asyncio
from copy import deepcopy
import json
import os
import re
from pathlib import Path
import stat
import subprocess
import sys
from unittest.mock import patch

import pytest

import program_cards as pc
from engine.meta import rules as meta_rules   # U04 P2: Program Core's key grammar builds every legacy key below
from oc_history_settings import load


CORE = 'ABC123'
ROOT = '[ap:ABC123]'
OTHER = '[ap:DEF456]'
UUID = '01234567-89ab-cdef-0123-456789abcdef'
CARD = '11111111-89ab-cdef-0123-456789abcdef'
AT = pc._at('2026-10-28 19:30')


def owed_item(owed_id, text, *, owners=('dan',), action_kind='action', state='open', urgency='batch', **extra):
    """One literal structured Owed record: the typed door parses no Dan:/Manager: prose into owners or actions."""
    return {'owed_id': owed_id, 'action_kind': action_kind, 'text': text, 'state': state,
            'owners': list(owners), 'urgency': urgency, **extra}


def parts(*, result=None, state='done', owed=None):
    out = pc.replace_parts(dict.fromkeys(pc.PARTS), by='forklift of Manager-Session-232', at=AT, purpose='A clear purpose.')
    if result is not None:
        out = pc.replace_parts(out, by='Conductor -001', at=AT + 60, result=result, state=state, owed=owed)
    return out


def quick_note(state='running', question=None):
    return ('```yaml\npolicy:\n  profile: quick\nquick_state:\n'
            f'  state: {state}\n  question: {json.dumps(question)}\n  updated: "2026-10-28 19:31"\n```')


class _FixtureRoom:
    """The offline Room seam for a named program's kind (program_cards._state): the fixture states it, as the
    engine's Room row would; production opens the real Room."""

    def __init__(self, kind):
        self.kind = kind

    def program(self, handle, *, index_only=False):
        assert index_only
        return {'ok': True, 'data': {'kind': self.kind}}


class Workflowy:
    """Real MCP response shapes, in memory, with explicit failure injection."""

    def __init__(self, *, quick=True, existing=None):
        self.root = {'id': UUID, 'name': f'{ROOT} ⚡ QUICK PROGRAM · Title: long — not cropped #prog-root',
                     'note': quick_note() if quick else '```yaml\nprogram_interface:\n  schema_version: 1\n```'}
        self._state_room = _FixtureRoom('quick' if quick else 'full')
        self.children = deepcopy(existing or [])
        self.calls = []
        self.fail = None
        self.now = AT + 121
        self.before_read = None

    async def read_note(self, handle):
        self.calls.append(('live', 'read', handle))
        if self.before_read:
            self.before_read(self)
            self.before_read = None
        record = next(c for c in self.children if c['id'] == handle)
        return record['name'], record['note']

    async def call(self, family, verb, params):
        self.calls.append((family, verb, deepcopy(params)))
        if self.fail == (family, verb):
            return json.dumps({'success': False, 'error': {'code': 'injected'}})
        await asyncio.sleep(0)  # concurrent same-loop writers must not block their owner
        if (family, verb) == ('node', 'scry'):
            assert params['depth'] == 1 and params['allow_anchor_dock']
            return json.dumps({'success': True, 'root': self.root, 'children': self.children,
                               'export_root_children_status': 'complete'})
        if (family, verb) == ('anchor', 'point.capture'):
            assert params['ap_id'] == 'auto' and params['record_kind'] == 'card' and params['tags'] == ['prog-card']
            assert params['parent_handle'] == UUID
            assert not any('#prog-card' in c['name'] for c in self.children), 'duplicate create'
            self.children.append({'id': CARD, 'name': '[ap:CARD01] ' + params['name'] + ' #prog-card', 'note': params['content'],
                                  'modifiedAt': self.now, 'parent_id': UUID})
            return json.dumps({'success': True, 'detail': {'root_node_ids': [CARD], 'ap_id': '[ap:CARD01]'}})
        if (family, verb) == ('node', 'edit'):
            record = next(c for c in self.children if c['id'] == params['node_handle'])
            record.update(note=params['note'], modifiedAt=self.now)
        elif (family, verb) == ('node', 'move'):
            assert params['position'] == 'top' and params['parent_handle'] == UUID
            record = next(c for c in self.children if c['id'] == params['node_handle'])
            self.children.remove(record)
            self.children.insert(0, record)
        elif (family, verb) == ('node', 'export'):
            return json.dumps({'nodes': [c for c in self.children if c['id'] == params['node_handle']]})
        else:
            raise AssertionError((family, verb, params))
        return json.dumps({'success': True, 'changed': True})


def record(note=None, **extra):
    return {'id': CARD, 'name': '📇 Card · Title #prog-card', 'note': note or pc.render_note(parts()),
            'modifiedAt': AT, 'parent_id': UUID, **extra}


def store(tmp_path, *, clock=None):
    return pc.ProgramCards(tmp_path / 'library' / 'app-marks' / 'program-cards', tmp_path / 'locks' / 'program-cards',
                           clock=clock or (lambda: AT + 120))


def run(coro):
    return asyncio.run(coro)


def seed_card(*, program=ROOT, kind='quick', owed=(), **fields):
    """Seed one typed Card row (and its typed Owed rows) as this test's explicit prior card.

    The compatibility JSON mirror and ``_save`` never seed typed truth; a fixture that needs a prior card writes it
    here, through CardsStore's own writers."""
    from engine.prog.cards import CardsStore
    from engine.store import Store
    with Store.open() as engine:
        cards = CardsStore(engine, clock=lambda: AT + 60)
        cards.upsert_card(program, kind=kind, updated_at=AT + 60, **fields)
        for item in owed:
            cards.put_owed(program, item['owed_id'], action_kind=item['action_kind'], text=item['text'],
                           state=item['state'], owners=item['owners'], urgency=item['urgency'],
                           source_ref=item.get('source_ref'), now=AT + 60)


def typed_row(core=CORE):
    """One typed Card row read back from CardsStore, the witness that a display or mirror changed no truth."""
    from engine.prog.cards import CardsStore
    from engine.store import Store
    with Store.open() as engine:
        return CardsStore.get_card(engine, core)


def seed_report(ident='[ap:RPT001]', *, title='The design', state='writing', created_at=AT + 300, landed=False):
    """Seed one typed report (and its landing) as this test's explicit committed fact; report_add only notifies."""
    from engine.prog.reports import ReportsStore
    from engine.store import Store
    handle = f'[ap:{pc.core_of(ident)}]'
    with Store.open() as engine:
        reports = ReportsStore(engine, clock=lambda: created_at)
        reports.open_report(handle, title=title, home_program=ROOT, trigger_kind='stop', state=state,
                            now=created_at)
        if landed:
            reports.land_report(handle, artifact_path=f'/reports/{pc.core_of(ident)}.html', html_sha256='a' * 64,
                                now=created_at + 60)


def land_report(ident='[ap:RPT001]', *, title=None, now=AT + 900):
    """Commit one typed landing as the HTML door does before it notifies the card mirror."""
    from engine.prog.reports import ReportsStore
    from engine.store import Store
    handle = f'[ap:{pc.core_of(ident)}]'
    with Store.open() as engine:
        ReportsStore(engine).land_report(handle, artifact_path=f'/reports/{pc.core_of(ident)}.html',
                                         html_sha256='b' * 64, title=title, now=now)


def typed_reports(program=ROOT):
    """The typed report rows as the test's witness that the card door never writes a second report authority."""
    from engine.prog.reports import ReportsStore
    from engine.store import Store
    with Store.open() as engine:
        return ReportsStore.list_reports(engine, home_program=program, limit=100)


def typed_owed(program=ROOT):
    """The typed Owed rows (with owners and state) as the test's witness for close/clear semantics."""
    from engine.prog.cards import CardsStore
    from engine.store import Store
    with Store.open() as engine:
        return CardsStore.list_owed(engine, program=program, limit=100)


@pytest.mark.parametrize("root_note,problem", [
    ("", "missing program_interface"),
    (quick_note(), "missing program_interface"),
    ("```yaml\nprogram_interface:\n  seal: [\n```", "program_interface does not parse"),
])
def test_card_write_checks_missing_identity_but_keeps_legacy_cards_writable(tmp_path, root_note, problem):
    wf = Workflowy()  # The original hand-made fixture has policy/quick_state but no program_interface.
    wf.root["note"] = root_note
    warnings = []
    cards = pc.ProgramCards(tmp_path / "cards", tmp_path / "locks", warn=warnings.append)
    card = run(cards.write(wf, ROOT, by="Manager", purpose="A hand-made scratch program."))
    assert card["core"] == CORE
    assert len(warnings) == 1 and problem in warnings[0] and "records_check" in warnings[0]
    assert wf.root["note"] == root_note  # no invented identity or authorization


@pytest.fixture(autouse=True)
def done_rule_off(monkeypatch):
    """The done rule is tested on its own, both ways (the Reports tests below); every other test here pins it off, so
    the release's one-line switch (DONE_NEEDS_REPORT = True) changes no unrelated expectation."""
    monkeypatch.setattr(pc, 'DONE_NEEDS_REPORT', False)


@pytest.fixture(autouse=True)
def migrated_prog_records(_private_engine_store):
    """Every card read or write here needs the typed cutover gates: this test's own engine store, all three schemas
    applied (prog, prog_cards, prog_reports), and ``prog_cards_meta.migrated_at`` plus ProgRecords' migration stamped.
    conftest's _private_engine_store already points OC_ENGINE_DIR at the test's folder and clears the live store;
    depending on it makes that certain before this fixture opens anything."""
    from engine.prog import ProgRecords, ensure
    from engine.prog.cards import CardsStore
    from engine.prog.reports import ReportsStore
    from engine.store import Store
    with Store.open() as store:
        ensure(store)
        CardsStore(store)
        ReportsStore(store)
        ProgRecords(store).mark_migrated(at=AT - 1000)
        with store.write("prog") as tx:
            tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES ('migrated_at', ?)",
                       (str(AT - 1000),))
    yield


@pytest.mark.parametrize("quick,state,expected", [(True, "done", 1), (True, "halted", 0), (False, "done", 0)])
def test_only_quick_transition_to_done_queues_allocator_removal(tmp_path, monkeypatch, quick, state, expected):
    import oc_allocator_queue
    calls = []
    monkeypatch.setattr(oc_allocator_queue, "card_done", calls.append)
    wf, cards = Workflowy(quick=quick), store(tmp_path)
    run(cards.write(wf, ROOT, by="M", purpose="Why"))
    run(cards.write(wf, ROOT, by="C", result="Landed", state=state))
    run(cards.write(wf, ROOT, by="C", result="Landed again", state=state))
    assert calls == [ROOT] * expected


def test_promoted_quick_program_keeps_its_full_done_entry(tmp_path, monkeypatch):
    import oc_allocator_queue
    calls = []
    monkeypatch.setattr(oc_allocator_queue, "card_done", calls.append)
    wf, cards = Workflowy(), store(tmp_path)
    run(cards.write(wf, ROOT, by="M", purpose="Why", kind="quick"))
    wf.root["note"] = "```yaml\npolicy:\n  profile: minimal\nquick_history:\n  state: promoted\n```"
    wf._state_room.kind = "full"                  # the promotion is Room's fact now, never the note's
    card = run(cards.write(wf, ROOT, by="C", result="Landed", state="done"))
    assert card["kind"] == "full" and not calls


def test_queue_hook_failure_never_changes_a_written_card(tmp_path, monkeypatch):
    import oc_allocator_queue
    def unavailable(program):
        raise OSError("scratch queue unavailable")
    monkeypatch.setattr(oc_allocator_queue, "card_done", unavailable)
    wf, cards = Workflowy(), store(tmp_path)
    run(cards.write(wf, ROOT, by="M", purpose="Why"))
    assert run(cards.write(wf, ROOT, by="C", result="Landed", state="done"))["result"]["state"] == "done"


def test_grammar_exact_and_round_trip():
    initial = parts()
    assert pc.render_note(initial) == ('**Purpose** · 2026-10-28 19:30 · forklift of Manager-Session-232\n\n'
                                       'A clear purpose.\n\n' + pc.FOOTER)
    complete = parts(result='What landed.\n\nWhat it means.',
                     owed=[owed_item('O-TRY', 'try it.'),
                           owed_item('O-BACK', 'bring it back.', owners=('manager',))])
    note = pc.render_note(complete)
    assert note.index('**Purpose**') < note.index('**Result**') < note.index('**Owed**')
    assert 'Conductor -001 · done' in note and '- Dan: try it.\n- Manager: bring it back.' in note
    # Today's parser is the historical prose grammar: owner labels render one way and are never typed truth again.
    parsed = pc.parse_note(note)
    assert parsed['owed']['items'] == ['Dan: try it.', 'Manager: bring it back.']
    assert {key: parsed[key] for key in ('purpose', 'progress', 'result', 'seal_request', 'reports')} == {
        key: complete[key] for key in ('purpose', 'progress', 'result', 'seal_request', 'reports')}
    assert pc.parse_note('') == dict.fromkeys(pc.PARTS)


def test_progress_round_trip_order_and_old_reader_safety(monkeypatch):
    original = parts(result='What landed.', owed=[owed_item('O-TRY', 'try it.')])
    complete = pc.replace_parts(original, by='Conductor -001', at=AT + 180, progress='~40% · Leg 3 of 5')
    note = pc.render_note(complete)
    present = [key for key in pc.PARTS if complete.get(key)]
    assert [note.index(f'**{key.title()}**') for key in present] == sorted(
        note.index(f'**{key.title()}**') for key in present)
    parsed = pc.parse_note(note)
    assert parsed['owed']['items'] == ['Dan: try it.']  # the historical parser's one-way string form
    assert {key: parsed[key] for key in ('purpose', 'progress', 'result', 'seal_request', 'reports')} == {
        key: complete[key] for key in ('purpose', 'progress', 'result', 'seal_request', 'reports')}
    with monkeypatch.context() as old:
        old.setattr(pc, 'PARTS', ('purpose', 'result', 'owed'))
        old.setattr(pc, '_HEADER', re.compile(
            r'^\*\*(Purpose|Result|Owed)\*\* · (\d{4}-\d\d-\d\d \d\d:\d\d) · (.+)$', re.M))
        old.setattr(pc, '_SECTION', re.compile(
            r'^\*\*(Purpose|Result|Owed)\*\*(?:[ \t]*·[^\n]*)?$', re.M))
        folded = pc.parse_note(note)
    assert '**Progress**' in folded['purpose']['text'] and '~40%' in folded['purpose']['text']
    assert folded['result'] == original['result']
    assert pc.render_note(folded).endswith('- Dan: try it.\n\n' + pc.FOOTER)
    facts = dict(live=True, quiet_since=None, sealed=False, mark=None)
    assert pc.group(complete, **facts) == pc.group(original, **facts)
    running = parts()
    progressed = pc.replace_parts(running, by='C', at=AT, progress='two lines, both underway')
    assert pc.group(progressed, **facts) == pc.group(running, **facts)


def test_progress_collapses_whitespace_and_preserves_other_parts():
    original = parts(result='Landed', owed=[owed_item('O-INSPECT', 'inspect')])
    updated = pc.replace_parts(original, by='C', at=AT + 120.25, progress='  ~40%\n \t·  Leg 3   of 5  ')
    assert updated['progress'] == {'text': '~40% · Leg 3 of 5', 'at': AT + 120.25, 'by': 'C'}
    for key in ('purpose', 'result', 'owed'):
        assert updated[key] == original[key]


@pytest.mark.parametrize('inferred', [False, True])
@pytest.mark.parametrize('explicit', [None, '~99% · delivered, awaiting acceptance',
                                      '100% · done — The local defect was fixed on both devices.'])
def test_done_result_stamps_progress_unless_explicit(inferred, explicit):
    original = pc.replace_parts(parts(), by='C', at=AT, progress='~98% · closing work remains')
    updated = pc.replace_parts(original, by='Conductor -002', at=AT + 60.25, result='Delivered.',
                               state=None if inferred else 'done', state_seen={'value': 'done'},
                               progress=explicit)
    expected = {'text': explicit or '100% · done — Delivered.', 'at': AT + 60.25, 'by': 'Conductor -002'}
    assert updated['progress'] == expected
    assert updated['progress']['at'] == updated['result']['at']
    assert updated['purpose'] == original['purpose']
    assert original['progress']['text'] == '~98% · closing work remains'


@pytest.mark.parametrize('account,opening', [
    ('The local defect was fixed. The evidence follows.', 'The local defect was fixed.'),
    ('A design went back to Dan; implementation remains in another program',
     'A design went back to Dan; implementation remains in another program'),
    ('  The local\n defect   was fixed!\n\nThe evidence follows.', 'The local defect was fixed!'),
    ('Dan asked, “Was it fixed?” Yes, on both devices.', 'Dan asked, “Was it fixed?”'),
    ('The host is live (version 2.4.2, latency 0.1 s). Details follow.',
     'The host is live (version 2.4.2, latency 0.1 s).'),
    ('The report is at https://example.com/report.html. Details follow.',
     'The report is at https://example.com/report.html.'),
])
def test_done_summary_excerpts_agent_prose_without_a_status_vocabulary(account, opening):
    updated = pc.replace_parts(parts(), by='C', at=AT, result=account, state='done')
    assert updated['progress']['text'] == '100% · done — ' + opening
    assert updated['result']['text'] == account.strip()


def test_done_summary_shortens_a_long_opening_at_a_word_boundary():
    opening = ('The rebuilt host is live: ' +
               'its existing sessions kept working throughout the release, ' * 8 +
               'without a restart.')
    updated = pc.replace_parts(parts(), by='C', at=AT, result=opening + ' Details follow.', state='done')
    summary = updated['progress']['text'].removeprefix('100% · done — ')
    assert len(summary) <= 240 and summary.endswith('…')
    assert opening.startswith(summary[:-1]) and opening[len(summary) - 1] == ' '
    assert updated['result']['text'] == opening + ' Details follow.'
    # The excerpt budget is not a new limit on the Conductor's explicit words.
    explicit = '100% · done — ' + opening
    assert len(explicit) > 240
    assert pc.replace_parts(parts(), by='C', at=AT, result='Delivered.', state='done',
                            progress=explicit)['progress']['text'] == explicit


@pytest.mark.parametrize('text', [None, '', ' \n\t ', 'x' * 300])
def test_done_summary_can_remain_bare_when_no_excerpt_fits(text):
    raw = {**parts(result='Delivered.'), 'progress': None}
    raw['result']['text'] = text
    assert pc.display_card(raw)['progress']['text'] == '100% · done'


@pytest.mark.parametrize('progress_at', [AT + 60, AT + 61])
@pytest.mark.parametrize('state,resumed,expected', [
    ('done', None, '100% · done — Delivered.'),
    ('done', AT + 60, '100% · done — Delivered.'),
    ('done', AT + 60.001, '100% · done'),
    ('halted', None, '100% · done'),
    ('running', None, '100% · done'),
])
def test_bare_done_read_gets_an_excerpt_only_while_done_and_keeps_its_stamp(
        progress_at, state, resumed, expected):
    raw = {**parts(result='Delivered. Details follow.', state=state), 'resumed_at': resumed,
           'progress': {'text': '100% · done', 'at': progress_at, 'by': 'Original writer'}}
    original = deepcopy(raw)
    shown = pc.display_card(raw)
    assert shown['progress'] == {**raw['progress'], 'text': expected}
    assert pc.display_card(shown) == shown
    assert raw == original


@pytest.mark.parametrize('state', ['halted', 'running'])
@pytest.mark.parametrize('estimate', [None, '~72% · one piece remains'])
def test_non_done_results_leave_omitted_progress_alone(state, estimate):
    original = parts()
    if estimate:
        original = pc.replace_parts(original, by='C', at=AT, progress=estimate)
    updated = pc.replace_parts(original, by='C', at=AT + 60, result='Current account.', state=state)
    assert updated['progress'] == original['progress']


@pytest.mark.parametrize('quick', [False, True])
def test_done_writer_persists_progress_in_the_same_workflowy_edit(tmp_path, quick):
    wf, cards = Workflowy(quick=quick), store(tmp_path, clock=lambda: AT + 120.25)
    run(cards.write(wf, ROOT, by='M', purpose='Why', progress='~98%'))
    wf.root['note'] = quick_note('done') if quick else ''
    wf.calls.clear()
    card = run(cards.write(wf, ROOT, by='Conductor -002', result='Delivered.',
                           state=None if quick else 'done'))
    assert card['progress'] == {'text': '100% · done — Delivered.', 'at': AT + 120.25, 'by': 'Conductor -002'}
    edits = [p for f, v, p in wf.calls if (f, v) == ('node', 'edit')]
    assert len(edits) == 1
    written = pc.parse_note(edits[0]['note'])
    assert written['progress']['text'] == '100% · done — Delivered.'
    assert written['progress']['at'] == written['result']['at']
    assert written['progress']['by'] == written['result']['by']
    assert cards.load(ROOT, strict=True) == card


@pytest.mark.parametrize('state,resumed,progress_at,expected', [
    ('done', None, AT, '100% · done — Account.'),
    ('done', AT + 60, AT, '100% · done — Account.'),  # Equal resume/Result is still current.
    ('done', AT + 60.001, AT, '~98%'),
    ('done', None, AT + 60, '~98%'),  # Same-call explicit Progress wins.
    ('done', None, AT + 61, '~98%'),
    ('halted', None, AT, '~98%'),
    ('running', None, AT, '~98%'),
])
def test_display_done_uses_the_existing_resume_boundary_without_mutating_parts(
        state, resumed, progress_at, expected):
    raw = {**parts(result='Account.', state=state), 'resumed_at': resumed,
           'progress': {'text': '~98%', 'at': progress_at, 'by': 'Earlier Conductor'}}
    original = deepcopy(raw)
    shown = pc.display_card(raw)
    assert shown['progress']['text'] == expected
    if expected == '100% · done — Account.':
        assert shown['progress'] == {'text': expected, 'at': raw['result']['at'], 'by': raw['result']['by']}
    assert raw == original
    shown['purpose']['text'] = 'A caller cannot change the source.'
    assert raw == original


@pytest.mark.parametrize('legacy', [None, '~98%', '100% · done'])
def test_old_done_display_load_and_all_never_rewrite_the_typed_record(tmp_path, legacy):
    cards = store(tmp_path)
    seed_card(purpose_text='A clear purpose.', purpose_at=AT, purpose_by='forklift', purpose_rev=1,
              purpose_why='initial', result_state='done', result_text='Delivered.', result_at=AT + 60,
              result_by='Earlier Conductor',
              progress_text=legacy, progress_at=None if legacy is None else AT + 60 if legacy == '100% · done' else AT,
              progress_by='Earlier Conductor' if legacy is not None else None)
    before = typed_row(CORE)
    expected = {'text': '100% · done — Delivered.', 'at': before['result_at'],
                'by': before['progress_by'] if legacy == '100% · done' else before['result_by']}
    assert cards.load(ROOT)['progress'] == expected
    assert cards.all([CORE])[CORE]['progress'] == expected
    raw_progress = cards.load(ROOT, strict=True)['progress']
    assert raw_progress == (None if legacy is None else {
        'text': legacy, 'at': before['progress_at'], 'by': 'Earlier Conductor'})
    assert typed_row(CORE) == before          # a derived display never writes typed truth
    assert not cards._path(CORE).exists()     # ... nor publishes a mirror


@pytest.mark.parametrize('legacy', ['~98%', '100% · done'])
def test_derived_done_progress_does_not_leak_into_unrelated_writes_or_resume(tmp_path, legacy):
    raw = parts(result='Delivered.')
    raw['progress'] = {'text': legacy, 'at': AT + 60 if legacy == '100% · done' else AT, 'by': 'Earlier Conductor'}
    seed_card(purpose_text='A clear purpose.', purpose_at=AT, purpose_by='forklift of Manager-Session-232',
              purpose_rev=1, purpose_why='initial', result_state='done', result_text='Delivered.',
              result_at=raw['result']['at'], result_by=raw['result']['by'],
              progress_text=legacy, progress_at=raw['progress']['at'], progress_by=raw['progress']['by'])
    wf, cards = Workflowy(), store(tmp_path)
    synced = run(cards.sync(wf, ROOT))
    assert synced['progress']['text'] == '100% · done — Delivered.'
    assert cards.load(ROOT, strict=True)['progress'] == raw['progress']
    changed = run(cards.write(wf, ROOT, by='M', owed=[owed_item('O-INSPECT', 'inspect')]))
    assert changed['progress']['text'] == '100% · done — Delivered.'
    assert pc.parse_note(wf.children[0]['note'])['progress'] == raw['progress']
    assert cards.load(ROOT, strict=True)['progress'] == raw['progress']
    resumed = cards.resume(ROOT, at=AT + 180)
    assert resumed['progress'] == raw['progress']  # The old display heal was never stored.
    cards.clock = lambda: AT + 180.25
    wf.now = AT + 180.25
    current = run(cards.write(wf, ROOT, by='C', progress='~20% · follow-up'))
    assert cards.load(ROOT)['progress'] == current['progress']
    assert current['progress']['text'] == '~20% · follow-up'
    run(cards.sync(wf, ROOT))
    assert cards.load(ROOT)['progress']['text'] == '~20% · follow-up'


@pytest.mark.parametrize('text', ['', ' \n\t ', 40, ['~40%']])
def test_progress_invalid_text_refuses_before_any_mutation(tmp_path, text):
    wf, cards = Workflowy(), store(tmp_path)
    with pytest.raises(ValueError, match='Progress needs non-empty text'):
        run(cards.write(wf, ROOT, by='C', progress=text))
    assert not wf.calls and not cards.lock_dir.exists()


def test_progress_write_keeps_precision_and_unchanged_line_writes_nothing(tmp_path):
    wf = Workflowy()
    clock = [AT + 121.25]
    cards = store(tmp_path, clock=lambda: clock[0])
    first = run(cards.write(wf, ROOT, by='M', purpose='First', owed=[owed_item('O-INSPECT', 'inspect')]))

    wf.root['note'] = quick_note('done')
    done = run(cards.write(wf, ROOT, by='C', result='Done'))
    clock[0] = wf.now = AT + 140.75
    wf.calls.clear()
    progressed = run(cards.write(wf, ROOT, by='C', progress='~40%'))
    assert sum(call[:2] == ('node', 'edit') for call in wf.calls) == 1
    assert progressed['purpose'] == first['purpose'] and progressed['owed'] == first['owed']
    assert progressed['result'] == done['result'] and progressed['progress']['at'] == AT + 140.75
    path = cards._path(CORE)
    before, stamp = path.read_bytes(), path.stat().st_mtime_ns
    wf.children.insert(0, {'id': 'job', 'name': 'Job', 'note': ''})  # Even a top move must be skipped.
    wf.calls.clear()
    clock[0] += 60
    assert run(cards.write(wf, ROOT, by='Another Conductor', progress=' ~40% \n')) == progressed
    assert path.read_bytes() == before and path.stat().st_mtime_ns == stamp
    assert not any(call[:2] in (('node', 'edit'), ('node', 'move'), ('node', 'export')) for call in wf.calls)


def test_unchanged_progress_writes_nothing_and_publishes_no_mirror(tmp_path):
    wf, cards = Workflowy(), store(tmp_path)
    run(cards.write(wf, ROOT, by='M', purpose='First'))
    current = run(cards.write(wf, ROOT, by='C', progress='~40%'))
    before = typed_row(CORE)
    path = cards._path(CORE)
    before_bytes, stamp = path.read_bytes(), path.stat().st_mtime_ns
    wf.calls.clear()
    again = run(cards.write(wf, ROOT, by='C', progress='~40%'))
    assert again == current
    assert typed_row(CORE) == before
    assert path.read_bytes() == before_bytes and path.stat().st_mtime_ns == stamp
    assert not any(call[:2] in (('node', 'edit'), ('node', 'move'), ('node', 'export')) for call in wf.calls)


def test_a_damaged_mirror_stamp_is_repaired_from_typed_truth(tmp_path):
    wf, cards = Workflowy(), store(tmp_path)
    run(cards.write(wf, ROOT, by='M', purpose='First'))
    run(cards.write(wf, ROOT, by='C', progress='~40%'))
    wf.children[0]['note'] = wf.children[0]['note'].replace(
        '**Progress** · 2026-10-28 19:32 · C', '**Progress** · broken stamp')
    wf.calls.clear()
    repaired = run(cards.write(wf, ROOT, by='C', result='Still going', state='running'))
    assert repaired['progress']['text'] == '~40%' and repaired['result']['text'] == 'Still going'
    assert pc.parse_note(wf.children[0]['note'])['progress']['text'] == '~40%'
    assert any(call[:2] == ('node', 'edit') for call in wf.calls)


@pytest.mark.parametrize('prefix', ['PROGRAM · ', '🔱 PROGRAM · ', '🐝 PROGRAM: ', '⚡ QUICK PROGRAM · '])
def test_card_title_strips_decorated_prefix_without_cropping(prefix):
    assert pc.program_title('[ap:ABC123] ' + prefix + 'Full title — including this tail #prog-root') == 'Full title — including this tail'


def test_existing_card_write_repairs_its_title_in_the_same_edit(tmp_path):
    seed_card(purpose_text='A clear purpose.', purpose_at=AT, purpose_by='forklift', purpose_rev=1,
              purpose_why='initial')
    wf = Workflowy(existing=[record()])
    wf.root['name'] = ROOT + ' 🔱 PROGRAM · Entire title — keep this tail #prog-root'
    card = run(store(tmp_path).write(wf, ROOT, by='Manager', owed='none'))
    edit = next(params for family, verb, params in wf.calls if (family, verb) == ('node', 'edit'))
    assert edit['name'] == '📇 Card · Entire title — keep this tail'
    assert card['title'] is None          # no JSON title authority; the canonical Room display supplies one


def test_halted_only_resume_uses_the_locked_current_result(tmp_path):
    cards = store(tmp_path)
    wf = Workflowy()
    run(cards.write(wf, ROOT, by='C', purpose='Why'))
    assert cards.resume(ROOT, at=AT + 300, halted_only=True) is None
    wf.root['note'] = quick_note('halted', 'Choose?')
    run(cards.write(wf, ROOT, by='C', result='Waiting'))
    assert cards.resume(ROOT, at=AT + 300, halted_only=True)['resumed_at'] == AT + 300
    assert cards.resume(ROOT, at=AT + 400, halted_only=True) is None


def test_purpose_revision_preserves_other_parts_and_reason():
    original = parts(result='Landed', owed=[owed_item('O-INSPECT', 'inspect')])
    revised = pc.replace_parts(original, purpose='New direction.', by='Conductor -002', at=AT + 120, why='discovery')
    assert original['purpose']['rev'] == 1
    assert revised['purpose']['rev'] == 2
    assert revised['result'] == original['result'] and revised['owed'] == original['owed']
    assert 'rev 2 · discovery' in pc.render_note(revised)
    parsed = pc.parse_note(pc.render_note(revised))
    replaced = pc.replace_parts(parsed, result='Second result', state='done', by='Conductor -002', at=AT + 180,
                                owed=revised['owed']['items'])
    assert replaced['purpose'] == revised['purpose']
    assert 'rev 2 · discovery' in pc.render_note(replaced)


def test_halt_prefills_owed_and_done_retains_seeded_owed():
    prefill = owed_item('halt-question', 'answer — Which route?', action_kind='decision')
    halted = pc.replace_parts(parts(), result='Decision needed.', by='Conductor -001', at=AT,
                             state_seen={'value': 'halted', 'question': 'Which route?'})
    assert halted['result']['state'] == 'halted'
    assert halted['owed']['items'] == [prefill]
    explicit = pc.replace_parts(parts(), result='Waiting', owed=[owed_item('O-FILE', 'obtain the file',
                                                                          owners=('manager',))],
                                by='C', at=AT, state_seen={'value': 'halted', 'question': 'Which route?'})
    assert explicit['owed']['items'] == [owed_item('O-FILE', 'obtain the file', owners=('manager',))]
    done = pc.replace_parts(halted, result='Done', state='done', by='C', at=AT)
    assert done['owed'] == halted['owed']
    cleared = pc.replace_parts(done, owed='none', by='Manager', at=AT)
    assert cleared['owed']['items'] == []
    assert pc.parse_note(pc.render_note(cleared))['owed']['items'] == []


def test_done_defaults_owed_none_and_full_requires_state():
    assert parts(result='Done')['owed']['items'] == []
    with pytest.raises(ValueError, match='Result needs'):
        pc.replace_parts(parts(), result='Not yet stopped', by='C', at=AT, state_seen={'value': 'running'})


def test_explicit_running_is_progress_and_inferred_running_still_refuses():
    progress = pc.replace_parts(parts(), result='Still going.', state='running', by='Conductor -001', at=AT + 120)
    assert progress['result']['state'] == 'running' and progress['result']['text'] == 'Still going.'
    assert progress['owed']['items'] == []
    note = pc.render_note(progress).replace(' · running', ' · Running')
    assert '· Running' in note and pc.parse_note(note)['result']['state'] == 'running'
    kept = pc.replace_parts(parts(result='Ask', state='halted',
                                  owed=[owed_item('O-ANSWER', 'answer — Which?', action_kind='decision')]),
                            result='Quota recovered.', state='running', by='C', at=AT + 180)
    assert kept['result']['state'] == 'running'
    assert kept['owed']['items'] == [owed_item('O-ANSWER', 'answer — Which?', action_kind='decision')]
    cleared = pc.replace_parts(kept, result='Quota recovered.', state='running', owed='none', by='C', at=AT + 181)
    assert cleared['owed']['items'] == []
    overridden = pc.replace_parts(parts(), result='Still going.', state='running', by='C', at=AT,
                                 state_seen={'value': 'halted', 'question': 'Which?'})
    assert overridden['result']['state'] == 'running' and overridden['owed']['items'] == []
    with pytest.raises(ValueError, match='Result needs'):
        pc.replace_parts(parts(), result='Not yet stopped', by='C', at=AT, state_seen={'value': 'running'})


@pytest.mark.parametrize('key', ['purpose', 'progress', 'result', 'owed'])
def test_limits_per_part(key, capsys):
    def change(n):
        value = ([owed_item('O-LONG', 'x' * (n - 5))] if key == 'owed' else 'x' * n)
        return pc.replace_parts(parts(), by='C', at=AT, state='done', **{key: value})
    change(700)
    assert capsys.readouterr().err == ''
    change(701)
    err = capsys.readouterr().err
    assert '701 characters' in err and 'UserWarning' not in err and 'program_cards.py' not in err
    change(1400)
    err = capsys.readouterr().err
    assert '1400 characters' in err and 'UserWarning' not in err
    with pytest.raises(ValueError, match='maximum 1400'):
        change(1401)


def test_read_side_does_not_refuse_long_or_informal_hand_edits():
    note = pc.render_note(parts()).replace('A clear purpose.', 'x' * 3000)
    note += '\n\n**Owed** · 2026-10-28 19:30 · Dan\n\nAn informal reminder.'
    parsed = pc.parse_note(note)
    assert parsed['purpose']['text'].startswith('x' * 3000)
    assert parsed['owed']['items'] == ['An informal reminder.']


def test_hand_edit_after_footer_excludes_footer_and_none_and_accepts_done_case():
    note = pc.render_note(parts(result='Landed')).replace(' · done', ' · Done') + '\n\nDan: try it.'
    parsed = pc.parse_note(note)
    assert parsed['result']['state'] == 'done'
    assert parsed['owed']['items'] == ['Dan: try it.']
    rendered = pc.render_note(parsed)
    assert rendered.count(pc.FOOTER) == 1 and '- none' not in rendered


@pytest.mark.parametrize('title,expected', [
    ('[ap:ABC123] ⚡ QUICK PROGRAM · Our title: whole — tail #prog-root #other', 'Our title: whole — tail'),
    ('[ap:ABC123] PROGRAM · Full title #prog-root', 'Full title'),
    ('PROGRAM: Full title', 'Full title'),
    ('A #tag mention in the middle is prose', 'A #tag mention in the middle is prose'),
])
def test_title_without_cropping(title, expected):
    assert pc.program_title(title) == expected


def test_find_exact_direct_tag_first_and_completed():
    rows = [{'id': 'no', 'name': 'has #prog-card in the middle'},
            {'id': 'postfix', 'name': 'Card #prog-card--expand'},
            record(completedAt=AT), record(id='second')]
    messages = []
    assert pc.find_card(rows, warn=messages.append)['id'] == CARD
    assert messages == [f'2 prog-card children; using the first ({CARD})']
    assert pc.find_card(rows[:2]) is None


def card_for_group(**updates):
    return {'kind': 'quick', **parts(result='Landed'), 'resumed_at': None, 'state_seen': None, **updates}


@pytest.mark.parametrize('live', [True, False, None])
def test_done_and_halted_outrank_liveness(live):
    kwargs = {'live': live, 'quiet_since': 0, 'sealed': False, 'mark': None}
    assert pc.group(card_for_group(), **kwargs)[0] == 'forgettable'
    assert pc.group(card_for_group(**parts(result='Ask', state='halted')), **kwargs) == ('needs_you', 'halted')


@pytest.mark.parametrize('live', [True, False, None])
def test_current_running_result_is_progress_not_a_stop(live):
    kwargs = {'live': live, 'quiet_since': 0, 'sealed': False, 'mark': None}
    card = card_for_group(**parts(result='Still going.', state='running'))
    # A running Result is progress, not a verdict: quiet past the grace it is stuck, as with no Result.
    assert pc.group(card, **kwargs) == (('needs_you', 'stuck') if live is False else ('running', 'running'))
    assert pc.group(card, **{**kwargs, 'quiet_since': None}) == ('running', 'running')
    assert pc.group(card_for_group(), **kwargs)[0] == 'forgettable'
    assert pc.group(card_for_group(**parts(result='Ask', state='halted')), **kwargs) == ('needs_you', 'halted')
    owed = card_for_group(**parts(result='Still going.', state='running',
                                  owed=[owed_item('O-REVIEW', 'review', action_kind='review')]))
    assert pc.group(owed, **kwargs) == ('needs_you', 'owed')

    assert pc.group(card, **{**kwargs, 'mark': 'keep'}) == ('needs_you', 'kept')
    assert pc.group(card, **{**kwargs, 'sealed': True}) == ('forgettable', 'sealed completed')
    superseded = card_for_group(**parts(result='Still going.', state='running'), resumed_at=AT + 61)
    assert pc.group(superseded, live=live, quiet_since=None, sealed=False, mark=None) == (
        'running', 'resumed; previous Result superseded')


def test_group_precedence_seal_owed_keep_question_and_no_card():
    kwargs = {'live': True, 'quiet_since': None, 'sealed': True, 'mark': 'keep'}
    assert pc.group(None, **{**kwargs, 'sealed': False, 'mark': None}) == ('unjudged', 'no card')
    assert pc.group(None, **kwargs) == ('needs_you', 'kept')
    assert pc.group(None, **{**kwargs, 'mark': None}) == ('forgettable', 'sealed completed')
    assert pc.group(card_for_group(**parts(result='Done',
                                           owed=[owed_item('O-REVIEW', 'review', action_kind='review')])),
                    **kwargs) == ('needs_you', 'owed')

    assert pc.group(card_for_group(), **kwargs) == ('needs_you', 'kept')
    halt = card_for_group(**parts(result='Ask', state='halted'),
                          state_seen={'value': 'halted', 'question': 'Which?', 'at': AT})
    assert pc.group(halt, **kwargs) == ('needs_you', 'halted · Which?')
    # A completed seal cannot beat halt/Owed/Keep; it can finish a card lacking
    # the older legacy Owed part once those explicit claims have been checked.
    assert pc.group(card_for_group(owed=None), **{**kwargs, 'mark': None}) == ('forgettable', 'sealed completed')


def test_manager_only_owed_never_reaches_needs_you_but_joint_ownership_does():
    running = card_for_group(**parts(result='Still going.', state='running'))
    facts = {'live': True, 'quiet_since': None, 'sealed': False, 'mark': None}
    manager = {**running, 'owed': {'items': [owed_item('O-M', 'mgr', owners=('manager',))],
                                   'at': AT, 'by': 'M'}}
    joint = {**running, 'owed': {'items': [owed_item('O-J', 'joint', owners=('dan', 'manager'))],
                                 'at': AT, 'by': 'M'}}
    assert pc.group(manager, **facts) == ('running', 'running')
    assert pc.group(joint, **facts) == ('needs_you', 'owed')


@pytest.mark.parametrize('age,expected', [(0, 'running'), (599, 'running'), (600, 'needs_you'), (601, 'needs_you')])
def test_quiet_grace_and_resumed_result(age, expected):
    with patch('program_cards.time.time', return_value=AT + 1000):
        for card in (card_for_group(result=None), card_for_group(resumed_at=AT + 61)):
            quiet = {'live': False, 'quiet_since': AT + 1000 - age}
            assert pc.group(card, **quiet, sealed=False, mark='keep')[0] == expected
            # R8: a completed seal ends the liveness questions: Keep still outranks it, never stuck or running
            assert pc.group(card, **quiet, sealed=True, mark='keep') == ('needs_you', 'kept')
            assert pc.group(card, **quiet, sealed=True, mark=None) == ('forgettable', 'sealed completed')
        assert pc.group(card_for_group(result=None), live=None, quiet_since=0, sealed=False, mark=None)[0] == 'running'


def test_a_completed_seal_ends_the_liveness_questions_but_never_hides_an_obligation():
    """R8 (b), (d), (g) of [ap:R8L9XH], [ap:EZYJDO]'s cases: a completed seal makes a superseded or missing Result
    neither stuck nor running; an Owed item still shows whoever it names (legacy seal prose is never reinterpreted by
    code: it stays owed until re-issued as the typed request); a current halt still outranks the seal; a stopped seal
    is unchanged."""
    with patch('program_cards.time.time', return_value=AT + 5000):
        quiet = {'live': False, 'quiet_since': AT, 'mark': None}
        superseded = card_for_group(resumed_at=AT + 61)
        assert pc.group(superseded, **quiet, sealed=False) == ('needs_you', 'stuck')                 # today's
        assert pc.group(superseded, **quiet, sealed='completed') == ('forgettable', 'sealed completed')
        assert pc.group(card_for_group(result=None), live=True, quiet_since=None, mark=None,
                        sealed='completed') == ('forgettable', 'sealed completed')
        # Only open typed Owed rows naming Dan are Dan's obligation: joint ownership counts, Manager-only does not.
        for owed, expected in (([owed_item('O-DAN', 'review', action_kind='review')], ('needs_you', 'owed')),
                               ([owed_item('O-JOINT', 'review', owners=('dan', 'manager'),
                                           action_kind='review')], ('needs_you', 'owed')),
                               ([owed_item('O-MGR', 'seal the program', owners=('manager',))],
                                ('forgettable', 'sealed completed'))):
            card = card_for_group(**parts(result='Done', owed=owed), resumed_at=AT + 61)
            assert pc.group(card, **quiet, sealed='completed') == expected
        halt = card_for_group(**parts(result='Ask', state='halted'),
                              state_seen={'value': 'halted', 'question': 'Which?', 'at': AT})
        assert pc.group(halt, **quiet, sealed='completed') == ('needs_you', 'halted · Which?')
        assert pc.group(superseded, **quiet, sealed='stopped') == ('forgettable', 'sealed · stopped')


def test_the_seal_part_is_the_cards_typed_seal_request_never_an_owed_line():
    """R8 (c) of [ap:R8L9XH]: the program's request that the Manager seal it is the card's Seal part, stamped
    · requested after the Result, its why in one line; it parses as seal_request {why, at, by}, never into Owed or the
    Result; none withdraws it; a damaged Seal stamp names its own repair, which the door can make."""
    card = pc.replace_parts(parts(result='Done', owed='none'), by='Conductor -004', at=AT + 120,
                            seal_request='done, nothing owed:\n  please   seal')
    note = pc.render_note(card)
    assert note.index('**Result**') < note.index('**Seal**') < note.index('**Owed**')
    assert '**Seal** · 2026-10-28 19:32 · Conductor -004 · requested\n\ndone, nothing owed: please seal' in note
    back = pc.parse_note(note)
    assert back['seal_request'] == {'why': 'done, nothing owed: please seal', 'at': pc._at('2026-10-28 19:32'),
                                    'by': 'Conductor -004'}
    assert back['owed']['items'] == [] and back['result']['text'] == 'Done'
    withdrawn = pc.replace_parts(back, by='Manager', at=AT + 180, seal_request='none')
    assert withdrawn['seal_request'] is None and '**Seal**' not in pc.render_note(withdrawn)
    assert pc.render_note(pc.replace_parts(back, by='M', at=AT + 180,
                                           owed=[owed_item('O-REVIEW', 'review', action_kind='review')])).count(
        '**Seal**') == 1

    damaged = note.replace(' · requested', '')
    with pytest.raises(ValueError, match='--seal-request'):
        pc.parse_note(damaged)
    assert pc.parse_note(damaged, replacing={'seal_request'})['seal_request'] is None
    with pytest.raises(ValueError, match='Seal request'):
        pc.replace_parts(back, by='M', at=AT, seal_request='x' * (pc.MAX_CHARS + 1))


def test_a_typed_seal_request_reads_done_seal_requested_until_a_seal_fulfils_it():
    """R8 (c), (e) of [ap:R8L9XH], through Program Core's lifecycle: a done card owing nothing whose Seal request no
    seal has fulfilled reads forgettable · done; seal requested (the Manager's act, never Dan's obligation, never
    owed); a seal, or a seal since the request later reopened, fulfils it; Owed, a halt and Keep still outrank it; a
    bare outcome reads no request."""
    from engine.meta import rules
    request = {'why': 'please seal', 'at': AT + 120, 'by': 'Conductor -004'}
    asking = lambda **written: card_for_group(**{**parts(**written), 'seal_request': request})  # noqa: E731
    card = asking(result='Done', owed='none')
    kwargs = {'live': False, 'quiet_since': None, 'mark': None}
    sealed_line = {'core': 'ABC123', 'sealed_at': (AT + 300) * 1000, 'seal': '[ap:SEAL01]', 'by': 'oc_seal'}
    assert pc.group(card, **kwargs, sealed=rules.lifecycle(None, request=request)) == ('forgettable',
                                                                                     'done; seal requested')
    assert pc.group(card, **kwargs, sealed=rules.lifecycle(sealed_line, request=request)) == ('forgettable',
                                                                                            'done; nothing owed')
    reopened = rules.lifecycle({**sealed_line, 'state': 'reopened'}, request=request)
    assert reopened['sealed'] is None and pc.group(card, **kwargs, sealed=reopened)[1] == 'done; nothing owed'
    assert pc.group(card, **kwargs, sealed=None) == ('forgettable', 'done; nothing owed')       # a bare outcome
    pending = rules.lifecycle(None, request=request)
    assert pc.group(asking(result='Done', owed=[owed_item('O-REVIEW', 'review', action_kind='review')]),
                    **kwargs, sealed=pending) == ('needs_you', 'owed')

    assert pc.group(card, **{**kwargs, 'mark': 'keep'}, sealed=pending) == ('needs_you', 'kept')
    assert pc.group(asking(result='Ask', state='halted'), **kwargs, sealed=pending) == ('needs_you', 'halted')
    resumed = {**card, 'resumed_at': AT + 200}
    assert pc.group(resumed, **kwargs, sealed=pending) == ('running', 'resumed; previous Result superseded')


def test_quick_done_without_result_and_full_promotion():
    done = card_for_group(result=None, state_seen={'value': 'done', 'at': AT})
    kwargs = {'live': True, 'quiet_since': None, 'sealed': False, 'mark': None}
    assert pc.group(done, **kwargs) == ('unjudged', 'done without a Result')
    assert pc.group({**done, 'resumed_at': AT + 1}, **kwargs)[0] == 'running'
    assert pc.group({**done, 'kind': 'full'}, **kwargs)[0] == 'running'
    assert pc.group(card_for_group(resumed_at=AT + 60), **kwargs)[0] == 'forgettable'  # equal isn't older
    assert pc.group(done, **{**kwargs, 'mark': 'keep'}) == ('needs_you', 'kept')
    assert pc.group(done, **{**kwargs, 'sealed': True}) == ('forgettable', 'sealed completed')
    assert pc.group({**done, 'owed': {'items': [owed_item('O-REVIEW', 'review', action_kind='review')],
                                      'at': AT, 'by': 'M'}}, **kwargs) == ('needs_you', 'owed')


def test_birth_creates_plain_tagged_top_card_and_exact_typed_schema(tmp_path):
    wf = Workflowy(existing=[{'id': 'job', 'name': 'Job', 'note': 'unchanged'}])
    cards = store(tmp_path)
    result = run(cards.write(wf, ROOT, by='forklift', purpose='For Dan.'))
    assert wf.children[0]['id'] == CARD and wf.children[1]['note'] == 'unchanged'
    assert wf.children[0]['name'] == '[ap:CARD01] 📇 Card · Title: long — not cropped #prog-card'
    assert result == cards.load(ROOT)
    assert result['root'] == ROOT and result['kind'] == 'quick' and result['card'] == '[ap:CARD01]'
    assert result['title'] is None and result['source'] == 'room'
    assert result['progress'] is result['result'] is result['reports'] is None
    assert result['owed'] == {'items': [], 'at': AT + 120, 'by': None}
    assert result['seal_request'] is None
    assert result['state_seen'] is None and result['workflowy_modified'] is None
    assert result['written_at'] == result['updated_at'] == AT + 120 and result['version'] >= 1
    assert {'program', 'card_ap', 'kind', 'purpose_text', 'purpose_rev', 'purpose_why', 'purpose_at', 'purpose_by',
            'progress_text', 'progress_at', 'progress_by', 'result_state', 'result_text', 'result_report_ap',
            'result_no_report_reason', 'result_at', 'result_by', 'seal_request_why', 'seal_request_at',
            'seal_request_by', 'last_rendered_sha256', 'updated_at', 'version'} <= set(result)
    assert set(result['purpose']) == {'text', 'at', 'by', 'rev', 'why'}
    assert result['purpose']['why'] == 'initial' and result['purpose']['rev'] == 1
    assert stat.S_IMODE(cards.lock_dir.stat().st_mode) == 0o700
    for path in cards.folder.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not any(c[0] == 'live' for c in wf.calls)
    assert sum(c[:2] == ('node', 'scry') for c in wf.calls) == 1  # AP already names its lock


def test_birth_before_root_note_written_can_supply_quick_kind(tmp_path):
    wf = Workflowy(quick=False)
    wf.root['note'] = ''
    result = run(store(tmp_path).write(wf, ROOT, by='forklift', purpose='For Dan.', kind='quick'))
    assert result['kind'] == 'quick' and result['state_seen'] is None


def test_repeat_writes_reuse_card_and_never_hydrate_a_hand_edited_mirror(tmp_path):
    wf, cards = Workflowy(), store(tmp_path)
    run(cards.write(wf, ROOT, by='forklift', purpose='First'))
    wf.root['note'] = quick_note('done')
    wf.before_read = lambda wf: wf.children[0].update(note=wf.children[0]['note'].replace('First', 'Dan changed this'))
    final = run(cards.write(wf, UUID, by='Conductor', result='Done'))
    assert final['purpose']['text'] == 'First'          # a mirror edit is display only, never typed truth
    assert 'Dan changed this' not in wf.children[0]['note']
    assert final['result']['state'] == 'done' and final['owed']['items'] == []
    assert len(wf.children) == 1
    assert sum((c[0], c[1]) == ('anchor', 'point.capture') for c in wf.calls) == 1
    assert any((c[0], c[1]) == ('live', 'read') for c in wf.calls)  # the live edit basis, never card truth


@pytest.mark.parametrize('damaged', [
    '**Result** · 2026-10-28 19:31 · Conductor',
    '**Result** · 2026-10-28 19:31 · Conductor · pending',
    '**Result** · 28 Oct 19:31 · Conductor · done',
])
def test_door_rewrites_a_damaged_result_stamp_from_typed_truth(tmp_path, damaged):
    owed = [owed_item('O-TRY', 'try it.')]
    seed_card(purpose_text='A clear purpose.', purpose_at=AT, purpose_by='forklift of Manager-Session-232',
              purpose_rev=1, purpose_why='initial', owed=owed)
    original = parts(result='Old', owed=owed)
    note = pc.render_note(original).replace('**Result** · 2026-10-28 19:31 · Conductor -001 · done', damaged)
    wf, cards = Workflowy(existing=[record(note=note)]), store(tmp_path)
    wf.root['note'] = quick_note('done')
    fixed = run(cards.write(wf, ROOT, by='C', result='Repaired'))
    assert fixed['purpose']['text'] == original['purpose']['text']
    assert [(i['owed_id'], i['text'], i['owners']) for i in fixed['owed']['items']] == [('O-TRY', 'try it.', ['dan'])]
    assert fixed['result']['text'] == 'Repaired' and fixed['result']['state'] == 'done'
    assert pc.parse_note(wf.children[0]['note'])['result']['text'] == 'Repaired'


def test_door_rewrites_a_damaged_purpose_stamp_from_typed_revision(tmp_path):
    wf, cards = Workflowy(), store(tmp_path)
    run(cards.write(wf, ROOT, by='M', purpose='First'))
    run(cards.write(wf, ROOT, by='M', purpose='Second'))
    wf.children[0]['note'] = wf.children[0]['note'].replace('2026-10-28 19:32', '28 Oct 19:32')
    fixed = run(cards.write(wf, ROOT, by='C', purpose='Repaired', why='discovery'))
    assert fixed['purpose']['rev'] == 3 and fixed['purpose']['text'] == 'Repaired'
    assert fixed['purpose']['why'] == 'discovery'


def test_purpose_revision_then_result_keeps_reason_in_typed_truth(tmp_path):
    wf, cards = Workflowy(), store(tmp_path)
    run(cards.write(wf, ROOT, by='forklift', purpose='First'))
    revised = run(cards.write(wf, ROOT, by='Conductor', purpose='Steered', why='steered'))
    assert revised['purpose']['rev'] == 2 and revised['purpose']['why'] == 'steered'
    wf.root['note'] = quick_note('done')
    run(cards.write(wf, ROOT, by='Conductor', result='Done'))
    assert 'rev 2 · steered' in wf.children[0]['note']


def test_replacing_one_part_retains_other_parts_precise_times(tmp_path):
    wf = Workflowy()
    clock = [AT + 121.25]
    cards = store(tmp_path, clock=lambda: clock[0])
    first = run(cards.write(wf, ROOT, by='M', purpose='First',
                            owed=[owed_item('O-REVIEW', 'review', action_kind='review')]))
    wf.root['note'] = quick_note('done')
    cards.resume(ROOT, at=AT + 120.5)
    done = run(cards.write(wf, ROOT, by='C', result='Done'))
    assert done['purpose'] == first['purpose'] and done['owed'] == first['owed']
    clock[0] = wf.now = AT + 140
    revised = run(cards.write(wf, ROOT, by='C', purpose='A discovery', why='discovery', owed='none'))
    assert revised['result'] == done['result']  # not rounded to 19:32:00, before resume
    assert revised['purpose']['at'] == AT + 140
    assert pc.group(revised, live=True, quiet_since=None, sealed=False, mark=None)[0] == 'forgettable'


def test_write_explicitly_closes_named_owed_rows_and_omission_preserves_them(tmp_path):
    wf, cards = Workflowy(), store(tmp_path)
    run(cards.write(wf, ROOT, by='M', purpose='Why', owed=[
        owed_item('O-A', 'answer A', action_kind='decision'),
        owed_item('O-B', 'review B', action_kind='review')]))
    assert {i['owed_id']: i['state'] for i in typed_owed()} == {'O-A': 'open', 'O-B': 'open'}
    run(cards.write(wf, ROOT, by='M', progress='~10%'))          # omission: no obligation closes
    assert {i['owed_id']: i['state'] for i in typed_owed()} == {'O-A': 'open', 'O-B': 'open'}
    closed = run(cards.write(wf, ROOT, by='M', owed_close=['O-A']))
    assert {i['owed_id']: i['state'] for i in typed_owed()} == {'O-A': 'done', 'O-B': 'open'}
    assert [(i['owed_id'], i['state']) for i in closed['owed']['items']] == [('O-A', 'done'), ('O-B', 'open')]
    assert 'answer A' not in pc.render_note(closed) and '- Dan: review B' in pc.render_note(closed)
    cleared = run(cards.write(wf, ROOT, by='M', owed='none'))    # explicit clear withdraws what is still open
    assert {i['owed_id']: i['state'] for i in typed_owed()} == {'O-A': 'done', 'O-B': 'withdrawn'}
    assert '\n\nnone\n\n' + pc.FOOTER in pc.render_note(cleared)


def test_parallel_async_writers_serialize_create_and_merge_parts(tmp_path):
    wf = Workflowy()
    first, second = store(tmp_path), store(tmp_path)

    async def exercise():
        await asyncio.gather(first.write(wf, ROOT, by='M', purpose='First'),
                             second.write(wf, ROOT, by='M', purpose='Second'))
        wf.root['note'] = quick_note('done')
        await asyncio.gather(first.write(wf, ROOT, by='C', result='Done'),
                             second.write(wf, ROOT, by='M', purpose='New purpose'))

    run(exercise())
    final = first.load(ROOT)
    assert len(wf.children) == 1 and final['result']['text'] == 'Done'
    assert final['purpose']['text'] == 'New purpose' and final['purpose']['rev'] == 3


@pytest.mark.parametrize('failure', [('anchor', 'point.capture'), ('node', 'move'), ('node', 'edit'), ('node', 'export')])
def test_a_mirror_failure_leaves_committed_typed_truth_intact(tmp_path, failure):
    wf, cards = Workflowy(), store(tmp_path)
    if failure == ('anchor', 'point.capture'):
        wf.fail = failure
        with pytest.raises(RuntimeError):
            run(cards.write(wf, ROOT, by='M', purpose='Committed, never captured'))
        assert cards.load(ROOT)['purpose']['text'] == 'Committed, never captured'   # typed truth, before any mirror
        assert not cards._path(CORE).exists()
        wf.fail = None
        retried = run(cards.write(wf, ROOT, by='M', purpose='Committed, never captured'))
        assert retried['purpose']['text'] == 'Committed, never captured'
        assert sum('#prog-card' in c['name'] for c in wf.children) == 1
    else:
        run(cards.write(wf, ROOT, by='M', purpose='Original'))
        if failure == ('node', 'move'):
            wf.children.insert(0, {'id': 'job', 'name': 'Job', 'note': ''})
        before = cards._path(CORE).read_bytes()
        wf.fail = failure
        with pytest.raises(RuntimeError):
            run(cards.write(wf, ROOT, by='M', purpose='Not mirrored'))
        assert cards.load(ROOT)['purpose']['text'] == 'Not mirrored'   # the committed mutation survives
        assert cards._path(CORE).read_bytes() == before                # the one-way mirror was not republished
        wf.fail = None
        retried = run(cards.write(wf, ROOT, by='M', purpose='Not mirrored'))
        assert retried['purpose']['text'] == 'Not mirrored'
        assert sum('#prog-card' in c['name'] for c in wf.children) == 1


def test_crash_publishing_the_mirror_leaves_committed_truth_and_retries_without_duplicate(tmp_path):
    wf, cards = Workflowy(), store(tmp_path)
    with patch.object(cards, '_save', side_effect=OSError('disk')):
        with pytest.raises(OSError):
            run(cards.write(wf, ROOT, by='M', purpose='Committed to typed truth'))
    assert cards.load(ROOT)['purpose']['text'] == 'Committed to typed truth'
    assert sum('#prog-card' in c['name'] for c in wf.children) == 1 and not cards._path(CORE).exists()
    healed = run(cards.sync(wf, ROOT))
    assert healed['purpose']['text'] == 'Committed to typed truth'
    retried = run(cards.write(wf, ROOT, by='M', purpose='Committed to typed truth'))
    assert retried['purpose']['text'] == 'Committed to typed truth'
    assert sum('#prog-card' in c['name'] for c in wf.children) == 1


def test_length_refusal_before_any_write_and_one_warning(tmp_path, capsys):
    wf, cards = Workflowy(), store(tmp_path)
    with pytest.raises(ValueError):
        run(cards.write(wf, ROOT, by='M', purpose='x' * 1401))
    assert wf.calls == [] and not cards.folder.exists()
    capsys.readouterr()
    run(cards.write(wf, ROOT, by='M', purpose='x' * 701))
    err = capsys.readouterr().err
    assert err.count('701 characters') == 1
    assert err.count('missing program_interface') == 1
    assert 'UserWarning' not in err and 'program_cards.py' not in err


def test_sync_returns_typed_truth_and_never_hydrates_a_hand_edited_mirror(tmp_path):
    wf = Workflowy()
    cards = store(tmp_path, clock=lambda: AT + 121.25)
    run(cards.write(wf, ROOT, by='M', purpose='Original'))
    wf.root['note'] = quick_note('done')
    run(cards.write(wf, ROOT, by='C', result='Done'))
    resumed = cards.resume(ROOT, at=AT + 120.5)
    assert pc.group(resumed, live=True, quiet_since=None, sealed=False, mark=None)[0] == 'forgettable'
    wf.children[0]['note'] = wf.children[0]['note'].replace('Original', 'Hand edit')
    wf.calls.clear()
    fresh = run(cards.sync(wf, ROOT, source='fresh'))
    assert fresh == cards.load(ROOT) and fresh['source'] == 'room'
    assert fresh['purpose']['text'] == 'Original'
    assert 'Hand edit' in wf.children[0]['note']           # read-only sync leaves the hand-edited mirror untouched
    assert fresh['result']['at'] == AT + 121.25 and fresh['resumed_at'] == AT + 120.5
    assert wf.calls == []                                   # sync reads typed truth: no Workflowy call at all
    wf.children[0].update(note=wf.children[0]['note'].replace('Original', 'Newer data'), modifiedAt=AT + 500)
    assert run(cards.sync(wf, ROOT)) == fresh
    run(cards.write(wf, ROOT, by='M', purpose='Original'))  # the next door rewrites the mirror from typed truth
    assert 'Hand edit' not in wf.children[0]['note']


def test_room_kind_promotion_is_typed_truth_not_a_note_fence(tmp_path):
    wf, cards = Workflowy(), store(tmp_path)
    run(cards.write(wf, ROOT, by='M', purpose='Original'))
    assert run(cards.sync(wf, ROOT))['state_seen'] is None
    wf.root['note'] = 'Full procedure, root note replaced'
    wf._state_room.kind = 'full'                  # the promotion is Room's fact now, never the note's
    promoted = run(cards.write(wf, ROOT, by='M'))
    assert promoted['kind'] == 'full' and promoted['state_seen'] is None
    assert promoted['card'] == '[ap:CARD01]' and sum('#prog-card' in c['name'] for c in wf.children) == 1
    assert run(cards.sync(wf, ROOT))['kind'] == 'full'


@pytest.mark.parametrize('updated', ['"2026-10-28 19:30:50.125"', '2026-10-28T23:30:50.125Z'])
def test_quick_state_accepts_seconds_iso_and_yaml_datetime(updated):
    wf = Workflowy()
    wf.root['note'] = quick_note('done').replace('"2026-10-28 19:31"', updated)
    kind, state = pc._state(wf.root, room=wf._state_room)
    assert kind == 'quick' and state['at'] == AT + 50.125
    card = {**parts(), 'kind': 'quick', 'result': None, 'state_seen': state}
    assert pc.group(card, live=True, quiet_since=None, sealed=False, mark=None) == ('unjudged', 'done without a Result')


def test_same_minute_resume_then_a_mirror_crash_leaves_the_current_verdict(tmp_path):
    wf = Workflowy()
    clock = [AT + 121.25]
    cards = store(tmp_path, clock=lambda: clock[0])
    run(cards.write(wf, ROOT, by='M', purpose='Original'))
    wf.root['note'] = quick_note('done')
    run(cards.write(wf, ROOT, by='C', result='First result'))
    cards.resume(ROOT, at=AT + 130)
    clock[0] = wf.now = AT + 140
    with patch.object(cards, '_save', side_effect=OSError('crashed before projection')):
        with pytest.raises(OSError):
            run(cards.write(wf, ROOT, by='C', result='New result'))
    healed = cards.load(ROOT, strict=True)
    assert healed['result']['at'] == AT + 140
    assert healed['result']['text'] == 'New result'
    assert pc.group(healed, live=True, quiet_since=None, sealed=False, mark=None)[0] == 'forgettable'


def test_resume_no_workflowy_calls_retains_provenance_and_no_card_is_noop(tmp_path):
    cards, wf = store(tmp_path), Workflowy()
    assert cards.resume(ROOT) is None
    run(cards.write(wf, ROOT, by='M', purpose='Original'))
    before, count = cards.load(ROOT), len(wf.calls)
    resumed = cards.resume(ROOT, at=AT + 1000)
    assert resumed['resumed_at'] == AT + 1000 and len(wf.calls) == count
    for key in before:
        if key not in ('resumed_at', 'written_at'):
            assert resumed[key] == before[key]
    assert cards.resume(ROOT, at=AT + 500)['resumed_at'] == AT + 1000


def test_completed_card_is_edited_and_no_typed_card_is_never_recovered_from_the_mirror(tmp_path):
    wf = Workflowy(existing=[record(completedAt=AT)])
    cards = store(tmp_path)
    assert cards.load(ROOT) is None and cards.all() == {}       # a Workflowy card is a mirror, not truth
    run(cards.write(wf, ROOT, by='M', purpose='Revision'))
    assert sum('#prog-card' in c['name'] for c in wf.children) == 1
    assert not any(c[:2] == ('anchor', 'point.capture') for c in wf.calls)
    empty = Workflowy()
    assert run(cards.sync(empty, ROOT)) is not None  # the typed card stays available without a Workflowy read
    assert empty.children == []
    assert run(store(tmp_path / 'empty').sync(empty, OTHER)) is None


def test_typed_reads_are_copying_and_other_instances_observe_them(tmp_path):
    cards, wf = store(tmp_path), Workflowy()
    run(cards.write(wf, ROOT, by='M', purpose='Original', owed=[owed_item('O-INSPECT', 'inspect')]))
    copied = cards.load(ROOT)
    copied['purpose']['text'] = 'Not persisted'
    copied['owed']['items'][0]['text'] = 'Not persisted'
    assert cards.load(CORE)['purpose']['text'] == 'Original'
    other = store(tmp_path)
    other.resume(CORE, at=AT + 1000)
    assert cards.load(ROOT)['resumed_at'] == AT + 1000
    assert cards.all()[CORE] == cards.load(ROOT)
    assert cards.all([ROOT, 'DEF456']) == {CORE: cards.load(ROOT)}
    path = cards._path(CORE)
    original = path.read_bytes()
    with patch('program_cards.mark_files.publish', side_effect=OSError('injected')):
        with pytest.raises(OSError):
            run(cards.write(wf, ROOT, by='M', progress='~50%'))
    assert typed_row(CORE)['progress_text'] == '~50%'   # committed before the failed one-way mirror
    assert path.read_bytes() == original                # the disposable mirror stays as it was
    # a local write needs no cache publish at all: the record lives in prog_records
    resumed = cards.resume(CORE, at=AT + 2000)
    assert resumed['resumed_at'] == AT + 2000 and path.read_bytes() == original


def test_program_lock_shared_with_another_process_and_survives_replace(tmp_path):
    import fcntl
    wf, cards = Workflowy(), store(tmp_path)
    run(cards.write(wf, ROOT, by='M', purpose='Original'))
    fd = cards._lock_fd(CORE)
    fcntl.flock(fd, fcntl.LOCK_EX)
    # The typed record and its lock inode are independent of the disposable JSON mirror.
    child = '''
import fcntl, sys
sys.path.insert(0, sys.argv[1])
from program_cards import ProgramCards
cards = ProgramCards(sys.argv[2], sys.argv[3])
fd = cards._lock_fd('ABC123')
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print('blocked', flush=True)
else:
    print('not blocked', flush=True)
import os
os.close(fd)
cards.resume('ABC123', at=9999999999)
'''
    proc = subprocess.Popen([sys.executable, '-c', child, str(Path(pc.__file__).parent),
                             str(cards.folder), str(cards.lock_dir)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == 'blocked'
        assert cards.load(CORE).get('resumed_at') is None
    finally:
        os.close(fd)
        stdout, stderr = proc.communicate(timeout=10)
    assert proc.returncode == 0, (stdout, stderr)
    assert cards.load(CORE)['resumed_at'] == 9999999999


def test_settings_path_and_bad_files(tmp_path, monkeypatch):
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'library_dir': str(tmp_path / 'custom'), 'lock_dir': str(tmp_path / 'locks')}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    cards = pc.ProgramCards()
    assert cards.folder == tmp_path / 'custom' / 'app-marks' / 'program-cards'
    assert cards.load(ROOT) is None and cards.all() == {}
    for bad in ('../../escape', 'program:ABC123', 'abc123'):
        with pytest.raises(ValueError):
            cards.load(bad)


def test_c1_library_folder_and_wsl_locks(tmp_path):
    settings, cards = load(), pc.ProgramCards()
    assert cards.folder == Path(settings.mark_path('cards'))
    assert cards.lock_dir == Path(settings.mark_lock('cards'))
    assert pc.ProgramCards(tmp_path / 'other').lock_dir == cards.lock_dir
    run(cards.write(Workflowy(), ROOT, by='M', purpose='Saved'))
    assert (cards.lock_dir / f'{CORE}.lock').is_file()
    assert not list(Path(settings.library_dir).rglob('*.lock'))


def test_c2_fchmod_failure_on_data_save_is_tolerated(tmp_path, monkeypatch):
    cards = pc.ProgramCards()
    fchmod = os.fchmod

    def refused(fd, mode):
        path = Path(os.readlink(f'/proc/self/fd/{fd}'))
        if path.parent == cards.folder and path.name.startswith('.'):
            raise OSError('DrvFs modes')
        return fchmod(fd, mode)

    monkeypatch.setattr(os, 'fchmod', refused)
    assert run(cards.write(Workflowy(), ROOT, by='M', purpose='Saved'))['purpose']['text'] == 'Saved'


def test_c3_mirror_files_are_never_enumerated_as_typed_truth(tmp_path):
    cards, wf = store(tmp_path), Workflowy()
    run(cards.write(wf, ROOT, by='M', purpose='Saved'))
    for filename in ('DEF456.json', 'ABC123.sync-conflict-x.json', '.ABC123-x.tmp', 'abc123.json'):
        (cards.folder / filename).write_text('{"core":"DEF456"}')
    assert list(cards.all()) == [CORE]
    assert cards.all()[CORE]['purpose']['text'] == 'Saved'


def test_c4_an_absent_typed_row_is_never_recovered_from_a_mirror_file(tmp_path):
    cards = store(tmp_path)
    cards.folder.mkdir(parents=True, exist_ok=True)
    cards._path(CORE).write_text(json.dumps({'core': CORE, 'schemaVersion': 1,
                                             'purpose': {'text': 'A mirror is not truth'}}))
    assert cards.load(ROOT) is None and cards.load(ROOT, strict=True) is None
    assert cards.all() == {} and cards.all([CORE]) == {}


def test_c5_an_unmigrated_cards_store_refuses_with_cards_migration_pending(tmp_path):
    from engine.prog.cards import CardsNotMigrated
    from engine.store import Store
    cards, wf = store(tmp_path), Workflowy()
    with Store.open() as engine, engine.write('prog') as tx:
        tx.execute("DELETE FROM prog_cards_meta WHERE key = 'migrated_at'")
    with pytest.raises(CardsNotMigrated):
        cards.load(ROOT)
    with pytest.raises(CardsNotMigrated):
        cards.all()
    with pytest.raises(CardsNotMigrated):
        run(cards.write(wf, ROOT, by='M', purpose='Never written'))
    assert wf.calls == []
    with Store.open() as engine:
        assert engine.read("SELECT program FROM prog_cards") == []


def test_c6_a_stale_expected_version_is_a_cas_conflict_that_changes_nothing(tmp_path):
    from engine.store import ProgConflict
    cards, wf = store(tmp_path), Workflowy()
    run(cards.write(wf, ROOT, by='M', purpose='Original'))
    before = typed_row(CORE)
    path = cards._path(CORE)
    original = path.read_bytes()
    wf.calls.clear()
    with pytest.raises(ProgConflict):
        run(cards.write(wf, ROOT, by='M', purpose='Changed', expected_version=before['version'] + 1))
    assert typed_row(CORE) == before and path.read_bytes() == original
    assert not any(call[:2] in (('node', 'edit'), ('node', 'move'), ('node', 'export')) for call in wf.calls)


def test_stopped_seal_is_dans_answer_and_completed_string_equals_true():
    kwargs = {'live': False, 'quiet_since': AT, 'mark': None}
    halt = card_for_group(**parts(result='Ask', state='halted'),
                          state_seen={'value': 'halted', 'question': 'Which?', 'at': AT})
    owed = card_for_group(**parts(result='Done',
                                  owed=[owed_item('O-REVIEW', 'review', action_kind='review')]))
    for card in (None, halt, owed, card_for_group(result=None)):
        assert pc.group(card, sealed='stopped', **kwargs) == ('forgettable', 'sealed · stopped')
        assert pc.group(card, sealed='stopped', **{**kwargs, 'mark': 'keep'}) == ('needs_you', 'kept')
        assert pc.group(card, sealed='completed', **kwargs) == pc.group(card, sealed=True, **kwargs)
        assert pc.group(card, sealed=None, **kwargs) == pc.group(card, sealed=False, **kwargs)
    assert pc.group(owed, sealed='completed', **kwargs) == ('needs_you', 'owed')   # a completed seal keeps Owed


def test_state_reads_a_root_note_stored_with_escaped_quotes():
    note = ('```yaml\npolicy:\n  profile: quick\n  job: &quot;[ap:ABC123]&quot;\n\nquick_state:\n'
            '  state: done\n  question: null\n  updated: &quot;2026-10-18 00:26&quot;\n```\n')
    kind, state = pc._state({'note': note})
    assert kind == 'quick' and state['value'] == 'done' and state['at'] == pc._at('2026-10-18 00:26')


# ----------------------------------------------------------------------------- the Reports part (HTML reports)

ORIGIN = 'https://workstation1.tailnet42a.ts.net:8505'


def landed(ident, name=None):
    return {'id': ident, 'name': name or f'Report {ident}', 'address': f'{ORIGIN}/r/{ident}/'}


def with_reports(card, *items, at=AT + 300):
    for minute, item in enumerate(items):   # whole minutes, so a parsed note equals the parts
        card = pc.replace_parts(card, by='oc.sh html', at=at + 60 * minute, report_add=item)
    return card


@pytest.fixture
def repository_origin(monkeypatch, tmp_path):
    """address() reads the repository's config/pane-remote.json, never this machine's live copy."""
    import phone_links_server
    monkeypatch.setattr(phone_links_server, 'LIVE_REMOTE_CONFIG', tmp_path / 'no-live-copy.json')


def test_a_card_with_no_reports_part_renders_byte_for_byte_as_before():
    card = pc.replace_parts(parts(result='What landed.\n\nWhat it means.', owed=[owed_item('O-TRY', 'try it.')]),
                            by='C', at=AT + 120, progress='~40% · Leg 3 of 5')
    note = ('**Purpose** · 2026-10-28 19:30 · forklift of Manager-Session-232\n\nA clear purpose.\n\n'
            '**Progress** · 2026-10-28 19:32 · C\n\n~40% · Leg 3 of 5\n\n'
            '**Result** · 2026-10-28 19:31 · Conductor -001 · done\n\nWhat landed.\n\nWhat it means.\n\n'
            '**Owed** · 2026-10-28 19:31 · Conductor -001\n\n- Dan: try it.\n\n' + pc.FOOTER)
    assert card['reports'] is None and pc.render_note(card) == note
    parsed = pc.parse_note(note)
    assert parsed['owed']['items'] == ['Dan: try it.']   # the historical parser's one-way text
    assert {key: parsed[key] for key in ('purpose', 'progress', 'result', 'seal_request', 'reports')} == {
        key: card[key] for key in ('purpose', 'progress', 'result', 'seal_request', 'reports')}


def test_reports_round_trip_between_result_and_owed():
    card = with_reports(parts(result='What landed.', owed=[owed_item('O-TRY', 'try it.')]),
                        {'id': 'RPT001', 'name': 'Who writes reports today', 'since': '18:02'},
                        landed('RPT002', 'Automatic HTML reports: the design · edge cases'))
    note = pc.render_note(card)
    assert note.index('**Result**') < note.index('**Reports**') < note.index('**Owed**')
    assert ('**Reports** · 2026-10-28 19:36 · oc.sh html\n\n'
            f'- Automatic HTML reports: the design · edge cases · [ap:RPT002] · {ORIGIN}/r/RPT002/\n'
            '- Who writes reports today · [ap:RPT001] · being written since 18:02\n\n**Owed**') in note
    assert card['reports'] == {'items': [landed('RPT002', 'Automatic HTML reports: the design · edge cases'),
                                         {'id': 'RPT001', 'name': 'Who writes reports today', 'since': '18:02'}],
                               'at': AT + 360, 'by': 'oc.sh html'}
    parsed = pc.parse_note(note)
    assert parsed['reports'] == card['reports'] and parsed['owed']['items'] == ['Dan: try it.']
    assert card['result'] == parts(result='What landed.', owed=[owed_item('O-TRY', 'try it.')])['result']


@pytest.mark.parametrize('owed', [[owed_item('O-TRY', 'try it.')], 'none'])
def test_an_older_reader_folds_reports_into_the_result_and_files_the_program_the_same(monkeypatch, owed):
    original = parts(result='What landed.', owed=owed)
    complete = with_reports(original, landed('RPT001'))
    note = pc.render_note(complete)
    with monkeypatch.context() as old:
        old.setattr(pc, 'PARTS', ('purpose', 'progress', 'result', 'owed'))
        old.setattr(pc, '_HEADER', re.compile(
            r'^\*\*(Purpose|Progress|Result|Owed)\*\* · (\d{4}-\d\d-\d\d \d\d:\d\d) · (.+)$', re.M))
        old.setattr(pc, '_SECTION', re.compile(
            r'^\*\*(Purpose|Progress|Result|Owed)\*\*(?:[ \t]*·[^\n]*)?$', re.M))
        folded = pc.parse_note(note)
        rewritten = pc.render_note(folded)
    assert folded['result']['text'].startswith('What landed.\n\n**Reports** · ')
    assert folded['result']['text'].endswith(f'- Report RPT001 · [ap:RPT001] · {ORIGIN}/r/RPT001/')
    assert folded['purpose'] == original['purpose']
    assert folded['owed']['items'] == ([] if owed == 'none' else ['Dan: try it.'])
    assert rewritten == note          # an older writer keeps the block, byte for byte, as Result text
    facts = dict(live=True, quiet_since=None, sealed=False, mark=None)
    assert pc.group(complete, **facts) == pc.group(original, **facts)


def test_reports_keep_ten_lines_newest_first_and_count_the_rest():
    card = with_reports(parts(), *(landed(f'RPT{n:03d}') for n in range(1, 13)))
    items = card['reports']['items']
    assert [i.get('id') for i in items[:10]] == [f'RPT{n:03d}' for n in range(12, 2, -1)]
    assert items[10:] == [{'earlier': 2}]
    assert pc.render_note(card).count('\n- ') == 11
    assert '- +2 earlier, tagged #prog-html under this program\n\n' in pc.render_note(card)
    card = with_reports(card, landed('RPT013'))
    assert card['reports']['items'][-1] == {'earlier': 3}
    assert pc.parse_note(pc.render_note(card))['reports'] == card['reports']


def test_reports_creation_order_survives_relanding_and_keeps_legacy_text():
    card = with_reports(parts(), landed('OLD001'), landed('OLD002'))
    card['reports']['items'] += [{'text': 'A hand-edited report line stays.'}, {'earlier': 4}]
    for n in (7, 2, 9, 1, 6, 3, 10, 4, 8, 5):
        card = with_reports(card, {**landed(f'RPT{n:03d}'), 'created_at': AT + n})
    assert [i['id'] for i in card['reports']['items'] if 'id' in i] == [f'RPT{n:03d}' for n in range(10, 0, -1)]
    assert card['reports']['items'][-2:] == [{'text': 'A hand-edited report line stays.'}, {'earlier': 6}]
    card = with_reports(card, landed('RPT006', 'The renamed report, landed again'))
    assert [i['id'] for i in card['reports']['items'] if 'id' in i] == [f'RPT{n:03d}' for n in range(10, 0, -1)]
    assert card['reports']['items'][4]['created_at'] == AT + 6
    assert card['reports']['items'][-1] == {'earlier': 6}


def test_report_creation_metadata_preserves_note_grammar_and_precise_part_clock():
    card = with_reports(parts(), {**landed('RPT001'), 'created_at': AT - 86400}, at=AT + 300.125)
    note = pc.render_note(card)
    assert 'created_at' not in note and ' · created ' not in note
    parsed = pc.parse_note(note)
    assert 'created_at' not in parsed['reports']['items'][0]
    healed = pc._retain_precision(parsed, card, modified=AT + 400)
    assert healed['reports'] == card['reports']
    rebuilt = pc._retain_precision(pc.parse_note(note), None, children=[
        {'name': '[ap:RPT001] 🖼️ HTML report', 'createdAt': AT - 86400, 'modifiedAt': AT + 86400}])
    assert rebuilt['reports']['items'][0]['created_at'] == AT - 86400
    missing = pc._retain_precision(pc.parse_note(note), None)
    assert 'created_at' not in missing['reports']['items'][0]


@pytest.mark.parametrize('created', [True, '2026-01-15', float('nan'), float('inf')])
def test_report_creation_metadata_rejects_non_timestamp_values(created):
    with pytest.raises(ValueError, match='creation time in epoch seconds'):
        with_reports(parts(), {**landed('RPT001'), 'created_at': created})


def test_the_same_report_is_replaced_and_moved_first_never_repeated():
    card = with_reports(parts(), {'id': '[ap:RPT001]', 'name': 'The design', 'since': '18:02'}, landed('RPT002'))
    card = with_reports(card, landed('RPT001', 'The design, landed'), at=AT + 900)
    assert card['reports']['items'] == [landed('RPT001', 'The design, landed'), landed('RPT002')]
    card = with_reports(card, landed('RPT002'), at=AT + 960)
    assert [i['id'] for i in card['reports']['items']] == ['RPT002', 'RPT001']


def test_report_add_takes_epoch_seconds_and_refuses_what_is_not_a_report():
    card = with_reports(parts(), {'id': 'RPT001', 'name': '  The\n design ', 'since': pc._at('2026-11-30 18:02')})
    assert card['reports']['items'] == [{'id': 'RPT001', 'name': 'The design', 'since': '18:02'}]
    for bad in ({'id': 'rpt001', 'name': 'x', 'since': '18:02'}, {'id': 'RPT001', 'name': ' ', 'since': '18:02'},
                {'id': 'RPT001', 'name': 'x'}, {'id': 'RPT001', 'name': 'x', 'since': '18:02', 'address': ORIGIN},
                {'id': 'RPT001', 'name': 'x', 'since': '6pm'}, {'id': 'RPT001', 'name': 'x', 'address': 'a b'},
                ['RPT001']):
        with pytest.raises(ValueError):
            pc.replace_parts(parts(), by='oc.sh html', at=AT, report_add=bad)


def test_a_hand_edited_reports_line_is_kept_as_text():
    card = with_reports(parts(), landed('RPT001'))
    note = pc.render_note(card).replace(f'- Report RPT001 · [ap:RPT001] · {ORIGIN}/r/RPT001/',
                                        '- Report RPT001 [ap:RPT001], now kept on the wiki')
    edited = pc.parse_note(note)
    assert edited['reports']['items'] == [{'text': 'Report RPT001 [ap:RPT001], now kept on the wiki'}]
    assert pc.render_note(edited) == note
    later = with_reports(edited, landed('RPT002'), at=AT + 900)
    assert later['reports']['items'] == [landed('RPT002'), {'text': 'Report RPT001 [ap:RPT001], now kept on the wiki'}]


@pytest.mark.parametrize('rule', [False, True])
def test_a_done_result_names_its_report_or_says_why_none(monkeypatch, rule, repository_origin):
    monkeypatch.setattr(pc, 'DONE_NEEDS_REPORT', rule)
    card = with_reports(parts(), {'id': 'RPT001', 'name': 'The design', 'since': '18:02'})
    if rule:
        with pytest.raises(ValueError) as refused:
            pc.replace_parts(card, by='C', at=AT + 600, result='Delivered.', state='done')
        text = str(refused.value)
        assert text.startswith('❌ A done Result names its HTML report, or says why there is none. Nothing was written.')
        assert '(newest on this card: The design [ap:RPT001])' in text and '--no-report "‹why, in a line›"' in text
        assert 'oc.sh html open --about "[ap:‹ROOT›]"' in text and '[ap:GHP6FU] §0' in text
        with pytest.raises(ValueError, match='newest on this card: none yet'):
            pc.replace_parts(parts(), by='C', at=AT + 600, result='Delivered.', state_seen={'value': 'done'})
    else:
        assert pc.replace_parts(card, by='C', at=AT + 600, result='Delivered.', state='done')['result']['text'] == 'Delivered.'
    named = pc.replace_parts(card, by='C', at=AT + 600, result='Delivered.', state='done', report='[ap:RPT001]')
    assert named['result']['text'] == f'Delivered.\n\nHTML report → The design · [ap:RPT001] · {ORIGIN}/r/RPT001/ (being written)'
    assert named['progress']['text'] == '100% · done — Delivered.'
    none = pc.replace_parts(card, by='C', at=AT + 600, result='Delivered.', state='done',
                            no_report=' the round changed\n nothing a reader needs ')
    assert none['result']['text'] == 'Delivered.\n\nHTML report: none — the round changed nothing a reader needs'
    assert pc.parse_note(pc.render_note(none)) == none
    for state in ('halted', 'running'):        # not a done stop: neither is needed, either may ride along
        assert pc.replace_parts(card, by='C', at=AT, result='Waiting.', state=state)['result']['text'] == 'Waiting.'
        assert pc.replace_parts(card, by='C', at=AT, result='Waiting.', state=state,
                                no_report='a halt').get('result')['text'].endswith('HTML report: none — a halt')


def test_report_must_be_on_this_card_and_the_flags_ride_only_with_a_result():
    card = with_reports(parts(), landed('RPT001'))
    with pytest.raises(ValueError, match=r'HTML report \[ap:ZZZZZZ\] is not on this card \(newest: Report RPT001'):
        pc.replace_parts(card, by='C', at=AT, result='Done.', state='done', report='[ap:ZZZZZZ]')
    long = 'x' * 201
    for kwargs, message in (({'report': '[ap:RPT001]'}, 'accompany --result'),
                            ({'no_report': 'why'}, 'accompany --result'),
                            ({'result': 'Done.', 'state': 'done', 'report': '[ap:RPT001]', 'no_report': 'why'}, 'not both'),
                            ({'result': 'Done.', 'state': 'done', 'no_report': ' \n '}, 'needs its reason'),
                            ({'result': 'Done.', 'state': 'done', 'no_report': long}, 'maximum 200'),
                            ({'result': 'Done.', 'state': 'done', 'report': 'RPT01'}, "report's"),):
        with pytest.raises(ValueError, match=message):
            pc.replace_parts(card, by='C', at=AT, **kwargs)
    limit = pc.replace_parts(card, by='C', at=AT, result='x' * 1400, state='done', report='RPT001',
                             warn=lambda _: None)
    assert limit['result']['text'].startswith('x' * 1400) and limit['result']['text'].endswith('/r/RPT001/')


def test_a_landing_clears_being_written_and_keeps_the_results_stamp(repository_origin):
    card = with_reports(parts(), {'id': 'RPT001', 'name': 'The design', 'since': '18:02'})
    done = pc.replace_parts(card, by='Conductor -002', at=AT + 600.5, result='Delivered.', state='done',
                            report='[ap:RPT001]')
    assert done['result']['text'].endswith(' (being written)')
    later = with_reports(done, landed('RPT001', 'The design'), at=AT + 1500)
    assert later['result'] == {**done['result'], 'text': f'Delivered.\n\nHTML report → The design · [ap:RPT001] · '
                                                        f'{ORIGIN}/r/RPT001/'}
    assert later['reports']['at'] == AT + 1500 and later['progress'] == done['progress']
    other = with_reports(done, landed('RPT009'), at=AT + 1500)   # another report's landing leaves the mark
    assert other['result'] == done['result']


def test_report_add_on_a_program_with_no_card_writes_nothing(tmp_path):
    wf, cards = Workflowy(), store(tmp_path)
    with pytest.raises(ValueError, match='a new card needs Purpose'):
        run(cards.write(wf, ROOT, by='oc.sh html', report_add={'id': 'RPT001', 'name': 'x', 'since': '18:02'}))
    assert not any(call[:2] in (('anchor', 'point.capture'), ('node', 'edit')) for call in wf.calls)
    assert cards.load(ROOT) is None
    seed_report('RPT001', title='x', state='writing')
    with pytest.raises(ValueError, match='a new card needs Purpose'):
        run(cards.write(wf, ROOT, by='oc.sh html', report_add={'id': 'RPT001', 'name': 'x', 'since': '18:02'}))
    assert cards.load(ROOT) is None
    run(cards.write(wf, ROOT, by='M', purpose='Why'))
    # report_add is a notification: an uncommitted report is never created by the card door
    run(cards.write(wf, ROOT, by='oc.sh html', report_add={'id': 'RPT009', 'name': 'x', 'since': '18:02'}))
    assert [r['report_ap'] for r in typed_reports()] == ['[ap:RPT001]']   # no second report authority
    assert 'RPT009' not in wf.children[0]['note']
    with pytest.raises(ValueError, match="report_add needs the report's id"):
        run(cards.write(wf, ROOT, by='oc.sh html', report_add={'name': 'x', 'since': '18:02'}))


def test_report_add_notifies_committed_typed_reports_and_the_done_call_names_one(
        tmp_path, monkeypatch, repository_origin):
    monkeypatch.setattr(pc, 'DONE_NEEDS_REPORT', True)
    wf = Workflowy()
    clock = [AT + 120.25]
    cards = store(tmp_path, clock=lambda: clock[0])
    run(cards.write(wf, ROOT, by='forklift', purpose='Why'))
    seed_report('RPT001', title='The design', state='writing', created_at=AT + 60)
    wf.calls.clear()
    opened = run(cards.write(wf, ROOT, by='oc.sh html',
                             report_add={'id': 'RPT001', 'name': 'The design', 'since': '18:02'}))
    assert [(i['id'], i['name']) for i in opened['reports']['items']] == [('RPT001', 'The design')]
    assert [(r['report_ap'], r['state']) for r in typed_reports()] == [('[ap:RPT001]', 'writing')]  # the door wrote none
    wf.root['note'] = quick_note('done')
    wf.calls.clear()
    with pytest.raises(ValueError) as refused:
        run(cards.write(wf, ROOT, by='Conductor -001', result='Delivered.'))
    assert 'oc.sh html open --about "[ap:ABC123]"' in str(refused.value)
    assert '(newest on this card: The design [ap:RPT001])' in str(refused.value)
    assert not any(call[:2] in (('node', 'edit'), ('anchor', 'point.capture')) for call in wf.calls)
    clock[0] = wf.now = AT + 180.5
    done = run(cards.write(wf, ROOT, by='Conductor -001', result='Delivered.', report='[ap:RPT001]'))
    assert done['result']['text'].endswith('/r/RPT001/ (being written)') and done['result']['at'] == AT + 180.5
    assert done['result']['report_ap'] == '[ap:RPT001]'
    clock[0] = wf.now = AT + 900.75
    land_report('RPT001', title='The design')
    landed_card = run(cards.write(wf, ROOT, by='oc.sh html', report_add=landed('RPT001', 'The design')))
    assert landed_card['result']['text'] == done['result']['text'][:-len(' (being written)')]
    assert [(i['id'], i.get('address')) for i in landed_card['reports']['items']] == [
        ('RPT001', f'{ORIGIN}/r/RPT001/')]
    assert pc.parse_note(wf.children[0]['note'])['reports']['items'] == [landed('RPT001', 'The design')]
    assert run(cards.sync(wf, ROOT)) == cards.load(ROOT)
    assert pc.group(landed_card, live=True, quiet_since=None, sealed=False, mark=None) == ('forgettable',
                                                                                            'done; nothing owed')


def test_a_damaged_reports_mirror_is_rewritten_from_typed_truth(tmp_path):
    wf, cards = Workflowy(), store(tmp_path)
    run(cards.write(wf, ROOT, by='forklift', purpose='First'))
    seed_report('RPT001', title='The design', state='writing', created_at=AT + 60)
    run(cards.write(wf, ROOT, by='oc.sh html',
                    report_add={'id': 'RPT001', 'name': 'The design', 'since': '18:02'}))
    lines = wf.children[0]['note'].splitlines()
    for n, line in enumerate(lines):
        if line.startswith('**Reports**'):
            lines[n] = '**Reports** · broken'
    wf.children[0]['note'] = '\n'.join(lines)
    seed_report('RPT002', title='The next design', state='writing', created_at=AT + 120)
    repaired = run(cards.write(wf, ROOT, by='oc.sh html',
                               report_add={'id': 'RPT002', 'name': 'The next design', 'since': '18:02'}))
    assert {i['id'] for i in repaired['reports']['items']} == {'RPT001', 'RPT002'}
    assert repaired['purpose']['text'] == 'First'
    assert '**Reports** · broken' not in wf.children[0]['note']


# ---------------------------------------------------------------------------- U03: Dan's pause ([ap:2UPBBM] §6.8)

PAUSED_AT = AT + 3600
IN_FORCE = {'in_force': True, 'since': PAUSED_AT, 'by': 'Dan', 'via': 'app:desktop', 'why': None, 'ref': None,
            'ended': None, 'underlying': 'done'}


def test_u03_the_card_rule_has_five_groups_paused_after_running():
    """DoD 13: GROUPS and their titles gain Paused, after Running."""
    assert pc.GROUPS == ('needs_you', 'running', 'paused', 'forgettable', 'unjudged')
    assert len(pc.GROUP_TITLES) == len(pc.GROUPS) and pc.GROUP_TITLES[pc.GROUPS.index('paused')] == 'Paused'
    assert pc.since_day(PAUSED_AT) == 'Oct 28' + ('' if pc.datetime.now(pc.EASTERN).year == 2026 else ', 2026')
    assert pc.since_day(None) == '?'


@pytest.mark.parametrize('live', [True, False, None])
def test_u03_a_pause_in_force_groups_done_halted_owed_and_kept_cards_paused(live):
    """§6.8, §9 P3: Program Core's pause in force is the group Paused for a done, halted (its question kept on the
    reason), owed or kept card, a running one and none, whatever the liveness."""
    day = pc.since_day(PAUSED_AT)
    kwargs = {'live': live, 'quiet_since': 0, 'sealed': None, 'mark': None, 'pause': IN_FORCE}
    assert pc.group(card_for_group(), **kwargs) == ('paused', f'paused since {day}')                       # done
    halt = card_for_group(**parts(result='Ask', state='halted'),
                          state_seen={'value': 'halted', 'question': 'Which?', 'at': AT})
    assert pc.group(halt, **kwargs) == ('paused', f'paused since {day} · halted · Which?')                 # parked
    assert pc.group(card_for_group(**parts(result='Ask', state='halted')), **kwargs)[1].endswith(' · halted')
    assert pc.group(card_for_group(**parts(result='Done',
                                           owed=[owed_item('O-REVIEW', 'review', action_kind='review')])),
                    **kwargs)[0] == 'paused'   # owed

    assert pc.group(card_for_group(), **{**kwargs, 'mark': 'keep'})[0] == 'paused'                           # kept
    assert pc.group(card_for_group(**parts(result='Go on.', state='running')), **kwargs)[0] == 'paused'
    assert pc.group(card_for_group(result=None), **kwargs)[0] == 'paused'                                    # no Result
    assert pc.group(None, **kwargs) == ('paused', f'paused since {day}')                                     # no card
    # the same halted card unpaused: Needs you, as before
    assert pc.group(halt, **{**kwargs, 'pause': None}) == ('needs_you', 'halted · Which?')


def test_u03_a_stopped_or_completed_seal_outranks_a_pause_and_an_unreadable_pause_is_never_read_either_way():
    """§6.8: a stopped or completed seal still outranks the pause; a pause Program Core cannot read is neither paused
    nor unpaused: Not yet judged (never Finished and forgettable)."""
    kwargs = {'live': None, 'quiet_since': None, 'mark': None, 'pause': IN_FORCE}
    assert pc.group(card_for_group(), **kwargs, sealed='stopped') == ('forgettable', 'sealed · stopped')
    assert pc.group(card_for_group(), **kwargs, sealed='completed') == ('forgettable', 'done; nothing owed')
    assert pc.group(None, **kwargs, sealed={'sealed': 'completed'}) == ('forgettable', 'sealed completed')
    assert pc.group(card_for_group(), **{**kwargs, 'mark': 'keep'}, sealed='stopped') == ('needs_you', 'kept')
    unknown = {'unknown': 'its pause block is doubled (2 blocks)'}
    assert pc.group(card_for_group(), live=None, quiet_since=None, mark=None, sealed=None, pause=unknown) == (
        'unjudged', 'its pause cannot be read: its pause block is doubled (2 blocks)')
    assert pc.group(card_for_group(), live=None, quiet_since=None, mark=None, sealed='completed',
                    pause=unknown) == ('forgettable', 'done; nothing owed')


def test_u03_without_a_pause_in_force_every_group_is_exactly_as_before():
    """§10: pause=None, or a pause that has ended, reproduces the rule's answer before U03 on every combination."""
    import itertools
    ended = {key: value for key, value in IN_FORCE.items() if key != 'underlying'}
    ended.update(in_force=False, ended={'by': 'unpause', 'at': PAUSED_AT + 60})
    cards = [None, card_for_group(), card_for_group(**parts(result='Ask', state='halted')),
             card_for_group(**parts(result='Go on.', state='running')),
             card_for_group(**parts(result='Done',
                                    owed=[owed_item('O-REVIEW', 'review', action_kind='review')])),
             card_for_group(result=None),
             card_for_group(resumed_at=AT + 61)]
    for card, live, quiet, sealed, mark in itertools.product(cards, (True, False, None), (None, 0),
                                                             (None, 'completed', 'stopped'), (None, 'keep')):
        facts = dict(live=live, quiet_since=quiet, sealed=sealed, mark=mark)
        before = pc.group(card, **facts)
        assert pc.group(card, **facts, pause=None) == before == pc.group(card, **facts, pause=ended), facts


def test_u03_pauses_asks_program_cores_index_once_and_only_the_paused_programs_views():
    """§5.4 through the real Program Core on in-memory adapters (test_engine_meta.meta_indexed): one overview() for
    the statuses, then program(p) for the paused only; the answer is Program Core's pause (since, by, via, underlying);
    no cores, no read; Program Core unreadable (the live opener, refused in tests) → {}."""
    from test_engine_meta import (C1, C2, PAUSED, QUICK_NOTE, card as host_card, meta_indexed, typed_pause)
    one, two = '[ap:PROG01]', '[ap:PROG02]'
    registry = lambda sid: [{'number': 1, 'execution': {'backend': 'claude', 'id': sid}}]   # noqa: E731
    meta = meta_indexed(roots={one: {'name': f'{one} Paused one #prog', 'note': QUICK_NOTE,
                                     'registry': registry(C1)},
                               two: {'name': f'{two} Running one #prog', 'note': QUICK_NOTE, 'registry': registry(C2)}},
                        claude=[host_card(C1, program=one, title=f'{one}-001 · Demo', created=PAUSED - 3600),
                                host_card(C2, program=two, title=f'{two}-001 · Demo', created=PAUSED - 3600)])
    typed_pause(meta)                                         # SQLite's prog_records is the one pause authority
    assert meta.step(PAUSED + 200)['errors'] == []
    asked = []
    real = meta.program
    overview = meta.overview()
    assert sorted((c.handle, c.status) for c in overview.programs) == sorted([(one, 'paused'), (two, 'running')])
    meta.program = lambda handle, **kw: asked.append(handle) or real(handle, **kw)
    found = pc.pauses(['PROG01', two, 'NOPE99', 'not a core'], meta=meta)
    assert list(found) == ['PROG01'] and asked == [one]
    assert found['PROG01']['in_force'] is True and found['PROG01']['since'] == PAUSED
    assert (found['PROG01']['by'], found['PROG01']['via'], found['PROG01']['underlying']) == ('Dan', 'app:desktop',
                                                                                               'running')
    assert pc.pauses([], meta=meta) == {} and asked == [one]
    assert pc.pauses(['PROG01']) == {}                          # the live opener refused: no pause shown, never a guess


# ----------------------------------------------------------------------------- U04 P2: the card Stop writer
# Locked UnitSpec [ap:06TT8A] rev 3 §6.5 (§9's P2 tests, §7 F1 and F12): ProgramCards.stop, typed_wait and milestone
# write the card record's local-only typed sections under the program's flock; resume says how its stamp came
# (resumed_how); write, sync and resume carry all four unchanged, and the note grammar never sees them. Every legacy key
# is built by Program Core's key grammar (rules.wait_key, rules.reanchor), never spelled here.

T1, T2 = AT + 600.5, AT + 1800.25    # two turn ends, sub-second as a turn end's time is
TYPED_KEYS = ('stop', 'waits', 'milestones', 'resumed_how')
SHA = '02c6c021bde2d26c424ad090e4d8487dd7afef6c'


def card_key(anchor):
    return meta_rules.wait_key(CORE, 'card', anchor, None)


def fresh_local_record():
    """A test fixture: drop this program's typed card, Owed and local rows, so the next instance starts empty."""
    from engine.store import Store
    with Store.open() as engine, engine.write("prog") as tx:
        tx.execute("DELETE FROM prog_owed_owners")
        tx.execute("DELETE FROM prog_owed")
        tx.execute("DELETE FROM prog_records")
        tx.execute("DELETE FROM prog_cards")


def halted_card(tmp_path, *, clock=None):
    """A full program's card, born through the real door and halted on its card: no typed section yet."""
    wf, cards = Workflowy(quick=False), store(tmp_path, clock=clock)
    run(cards.write(wf, ROOT, by='forklift', purpose='Why this program exists.'))
    run(cards.write(wf, ROOT, by='Conductor -001', result='Waiting on Dan.', state='halted',
                    owed=[owed_item('O-CHOOSE', 'choose', action_kind='decision')]))
    return wf, cards


def sections(card):
    return {key: deepcopy(card.get(key)) for key in TYPED_KEYS}


def stored(cards):
    """The local record as W4-B holds it: a stable witness of every prog_records row for this program (the JSON cache
    is only the rebuildable Workflowy projection, so unchanged bytes there prove nothing about local writes)."""
    from engine.store import Store
    with Store.reader() as reader:
        rows = reader.read("SELECT program, kind, id, version, body, updated_at FROM prog_records "
                           "WHERE program = ? ORDER BY kind, id", (ROOT,))
        return [(row["program"], row["kind"], row["id"], row["version"], row["body"], row["updated_at"])
                for row in rows]


def test_stop_opens_an_episode_with_since_stops_last_at_identity(tmp_path):
    wf, cards = halted_card(tmp_path)
    calls, before = len(wf.calls), cards.load(ROOT, strict=True)
    key = card_key(int(T1))
    card = cards.stop(ROOT, at=T1, identity=[key, 'D-0413'], since=T1, by='engine watch')
    episode = {'since': T1, 'stops': 1, 'last_at': T1, 'anchor': int(T1), 'identity': ['D-0413', key], 'ended': None}
    assert card['stop'] == episode and type(card['stop']['anchor']) is int
    after = cards.load(ROOT, strict=True)
    assert after['stop'] == episode                                      # persisted: sorted, one anchor, still open
    assert 'waits' not in after                                          # a decision with no typed item: nothing written
    assert len(wf.calls) == calls                                        # local only: no Workflowy call
    assert ({k: v for k, v in after.items() if k not in ('stop', 'written_at')}
            == {k: v for k, v in before.items() if k != 'written_at'})
    # a halt that began before Program Core recorded stops opens its episode with since unknown, never invented
    fresh_local_record()                                             # a second program's empty local record
    _, other = halted_card(tmp_path / 'other')
    assert other.stop(ROOT, at=T2, identity=[card_key(int(T2))], since=None, by='engine watch')['stop'] == {
        'since': None, 'stops': 1, 'last_at': T2, 'anchor': int(T2), 'identity': [card_key(int(T2))], 'ended': None}


def test_stop_on_an_open_episode_counts_and_keeps_since(tmp_path):
    _, cards = halted_card(tmp_path)
    key = card_key(int(T1))
    cards.stop(ROOT, at=T1, identity=[key], since=None, by='engine watch')
    card = cards.stop(ROOT, at=T1 + 60, identity=[key], since=T1 + 60, by='engine watch')
    assert card['stop'] == {'since': None, 'stops': 2, 'last_at': T1 + 60, 'anchor': int(T1), 'identity': [key],
                            'ended': None}
    card = cards.stop(ROOT, at=T2, identity=['D-0413', key], since=T2, by='engine watch')   # the turn end's own set
    assert card['stop'] == {'since': None, 'stops': 3, 'last_at': T2, 'anchor': int(T1), 'identity': ['D-0413', key],
                            'ended': None}


def test_stop_at_or_before_last_at_changes_nothing(tmp_path):
    _, cards = halted_card(tmp_path)
    key = card_key(int(T2))
    first = cards.stop(ROOT, at=T2, identity=[key], since=None, by='engine watch')
    before = stored(cards)
    for at in (T2, T2 - 0.25, T1):                                       # the same turn end decided again, or an older one
        again = cards.stop(ROOT, at=at, identity=[key, 'D-0413'], since=at, by='engine watch')
        assert again['stop'] == first['stop'] == {'since': None, 'stops': 1, 'last_at': T2, 'anchor': int(T2),
                                                  'identity': [key], 'ended': None}
    assert stored(cards) == before                                       # counted once: nothing written


def test_stop_with_close_ends_the_old_episode_and_opens_a_new_one(tmp_path):
    _, cards = halted_card(tmp_path)
    old = card_key(int(T1))
    cards.stop(ROOT, at=T1, identity=[old], since=T1, by='engine watch')
    cards.stop(ROOT, at=T1 + 60, identity=[old], since=None, by='engine watch')
    close = {'at': T1 + 300, 'why': 'resumed', 'ref': ROOT}
    before = stored(cards)
    with pytest.raises(ValueError, match='anchor'):   # closed first, the new episode's anchor is int(T2): a key not re-keyed
        cards.stop(ROOT, at=T2, identity=[old], since=None, by='engine watch', close=close)
    assert stored(cards) == before                                       # refused: nothing written, the close included
    new = meta_rules.reanchor(old, int(T2))
    card = cards.stop(ROOT, at=T2, identity=[new], since=T2, by='engine watch', close=close)
    assert card['stop'] == {'since': T2, 'stops': 1, 'last_at': T2, 'anchor': int(T2), 'identity': [new], 'ended': None}
    # without a close, an open episode counts instead, keeping its since and anchor
    assert cards.stop(ROOT, at=T2 + 60, identity=[new], since=T2 + 60, by='engine watch')['stop'] == {
        'since': T2, 'stops': 2, 'last_at': T2 + 60, 'anchor': int(T2), 'identity': [new], 'ended': None}
    # an episode the record already holds as ended (a fixture: no writer leaves one) is followed by a new episode
    from engine.store import Store
    with Store.open() as engine, engine.write("prog") as tx:
        row = tx.execute("SELECT body FROM prog_records WHERE program=? AND kind='stop' AND id='current'",
                         (ROOT,)).fetchone()
        body = json.loads(row["body"])
        body['ended'] = close
        tx.execute("UPDATE prog_records SET body=?, version=version+1 "
                   "WHERE program=? AND kind='stop' AND id='current'",
                   (json.dumps(body, sort_keys=True, separators=(",", ":")), ROOT))
    later = int(T2) + 600
    assert cards.stop(ROOT, at=later, identity=[card_key(later)], since=None, by='engine watch')['stop'] == {
        'since': None, 'stops': 1, 'last_at': later, 'anchor': later, 'identity': [card_key(later)], 'ended': None}
    # a close that is not a positive ending record is refused before anything is written
    before = stored(cards)
    for bad in ({'at': T2, 'why': 'delivered', 'ref': None}, {'at': 'soon', 'why': 'resumed', 'ref': None},
                {'at': T2, 'why': 'resumed', 'ref': 7}, 'resumed'):
        with pytest.raises(ValueError):
            cards.stop(ROOT, at=later + 300, identity=[card_key(later + 300)], since=None, by='engine watch',
                       close=bad)
    assert stored(cards) == before


def test_stop_without_a_card_record_is_a_no_op(tmp_path):
    cards = store(tmp_path)
    assert cards.stop(ROOT, at=T1, identity=[card_key(int(T1))], since=None, by='engine watch') is None
    assert cards.stop(ROOT, at=T1, identity=['D-0413'], since=T1, by='engine watch') is None
    assert not cards._path(CORE).exists() and not cards.folder.exists()   # writes nothing


def test_stop_refuses_an_empty_identity_or_mixed_anchors(tmp_path):
    _, cards = halted_card(tmp_path)
    before = stored(cards)
    for identity, word in (([], 'identity'),
                           ([card_key('next')], 'anchor'),                              # a key no episode has taken
                           ([card_key(int(T1) - 60)], 'anchor'),                        # a key at another episode's anchor
                           ([card_key(int(T1)), meta_rules.wait_key(CORE, 'quick_state', int(T1) + 1, 'Q?')], 'anchor')):
        with pytest.raises(ValueError, match=word):
            cards.stop(ROOT, at=T1, identity=identity, since=None, by='engine watch')
    for identity in (['w:ABC123:card:12:abc123'], [''], [None], [7], 'D-0413'):        # malformed key, not ids, a string
        with pytest.raises(ValueError):
            cards.stop(ROOT, at=T1, identity=identity, since=None, by='engine watch')
    for at, since in (('soon', None), (None, None), (float('nan'), None), (-1.0, None), (True, None), (T1, 'then')):
        with pytest.raises(ValueError):
            cards.stop(ROOT, at=at, identity=['D-0413'], since=since, by='engine watch')
    assert stored(cards) == before                                       # every refusal wrote nothing
    # on an open episode, a later stop's legacy keys carry the episode's anchor, never the turn end's own second
    key = card_key(int(T1))
    cards.stop(ROOT, at=T1, identity=[key], since=None, by='engine watch')
    before = stored(cards)
    with pytest.raises(ValueError, match='anchor'):
        cards.stop(ROOT, at=T2, identity=[card_key(int(T2))], since=None, by='engine watch')
    assert stored(cards) == before


def test_write_sync_and_resume_carry_the_typed_sections_and_resumed_how(tmp_path):
    wf, cards = halted_card(tmp_path)
    assert not set(cards.load(ROOT, strict=True)) & set(TYPED_KEYS)      # an old record has none of the four
    run(cards.write(wf, ROOT, by='Conductor -001', progress='~40% · Leg 3 of 5'))
    run(cards.sync(wf, ROOT))
    assert not set(cards.load(ROOT, strict=True)) & set(TYPED_KEYS)      # and no door adds one
    cards.typed_wait(ROOT, decision='D-0413', ref='[ap:FDRTH6]', since=T1 - 100, by='Docket')
    cards.stop(ROOT, at=T1, identity=['D-0413', card_key(int(T1))], since=T1, by='engine watch')
    cards.milestone(ROOT, name='production-pass', on=SHA, at=T1 + 30, record='[ap:4NWM0T]', by='Conductor -003',
                    revision=1)
    cards.resume(ROOT, at=T1 + 40, halted_only=True)
    kept = sections(cards.load(ROOT, strict=True))
    assert kept['resumed_how'] == 'delivery' and all(kept.values())
    # every door keeps all four exactly: a Result, a Progress line (twice: the unchanged-text path), Owed alone, Purpose
    for change in (dict(result='Waiting on Dan, again.', state='halted'), dict(progress='~60% · Leg 4 of 5'),
                   dict(progress='~60% · Leg 4 of 5'),
                   dict(owed=[owed_item('O-CHOOSE', 'choose between A and B', action_kind='decision')]),
                   dict(purpose='A new direction.', why='discovery')):
        written = run(cards.write(wf, ROOT, by='Conductor -001', **change))
        assert sections(written) == kept == sections(cards.load(ROOT, strict=True)), change
    # sync is a read-only typed refresh: a hand-edited mirror neither hydrates truth nor disturbs the local sections
    wf.children[0].update(note=wf.children[0]['note'].replace('A new direction.', 'A hand edit.'), modifiedAt=AT + 2000)
    synced = run(cards.sync(wf, ROOT, source='fresh'))
    assert synced['purpose']['text'] == 'A new direction.' and sections(synced) == kept
    assert 'A hand edit.' in wf.children[0]['note']      # read-only sync leaves the hand-edited mirror untouched
    # a typed write carries them just the same and rewrites the mirror from typed truth
    written = run(cards.write(wf, ROOT, by='Conductor -001', purpose='A newer direction.', why='steered'))
    assert sections(written) == kept == sections(cards.load(ROOT, strict=True))
    assert 'A hand edit.' not in wf.children[0]['note']
    # resume restamps only its own two fields
    resumed = cards.resume(ROOT, at=T2)
    assert (resumed['resumed_at'], resumed['resumed_how']) == (T2, 'accepted')
    assert {k: v for k, v in sections(resumed).items() if k != 'resumed_how'} == {
        k: v for k, v in kept.items() if k != 'resumed_how'}


U04_TYPED = {   # the four local sections as P2 writes them (a fixture: no new method is called, so this passes at the base)
    'stop': {'since': None, 'stops': 2, 'last_at': AT + 900.5, 'anchor': int(AT + 600),
             'identity': ['D-0413', card_key(int(AT + 600))], 'ended': None},
    'waits': [{'id': 'D-0413', 'decision': 'D-0413', 'source': 'typed', 'ref': '[ap:FDRTH6]', 'words': None,
               'since': AT + 500.0, 'anchor': int(AT + 600), 'ended': None, 'from': None}],
    'milestones': [{'name': 'production-pass', 'on': SHA, 'at': AT + 700.0, 'record': '[ap:4NWM0T]',
                    'by': 'Conductor -003', 'source': 'typed', 'revision': 1}],
    'resumed_how': 'accepted'}


def test_render_note_is_byte_identical_with_typed_sections_present(tmp_path):
    """*Preserved* (§10.3): the note grammar renders only PARTS, so the typed sections never reach the card's note."""
    fixtures = [parts(),
                parts(result='Landed', owed=[owed_item('O-INSPECT', 'inspect')]),
                parts(result='Choose?', state='halted',
                      owed=[owed_item('O-CHOOSE', 'choose A or B', action_kind='decision')]),
                pc.replace_parts(parts(result='Going on.', state='running'), by='C', at=AT + 120,
                                 progress='~40% · Leg 3 of 5'),
                pc.replace_parts(parts(result='Done', owed='none'), by='C', at=AT + 180,
                                 seal_request='done and nothing owed: please seal'),
                with_reports(parts(result='What landed.', owed=[owed_item('O-TRY', 'try it.')]),
                             {'id': 'RPT001', 'name': 'Being written', 'since': '18:02'}, landed('RPT002'))]
    for card in fixtures:
        typed = {**card, **deepcopy(U04_TYPED)}
        assert pc.render_note(typed) == pc.render_note(card)
        assert pc.parse_note(pc.render_note(typed)) == pc.parse_note(pc.render_note(card))
    # through the door: the same write on a record carrying the four local sections publishes the same note, byte for byte
    notes = []
    for n, typed in enumerate((False, True)):
        fresh_local_record()
        wf, cards = Workflowy(quick=False), store(tmp_path / str(n))
        run(cards.write(wf, ROOT, by='forklift', purpose='Why this program exists.'))
        if typed:
            cards.typed_wait(ROOT, decision='D-0413', ref='[ap:FDRTH6]', since=T1 - 100, by='Docket')
            cards.stop(ROOT, at=T1, identity=['D-0413', card_key(int(T1))], since=T1, by='engine watch')
            cards.milestone(ROOT, name='production-pass', on=SHA, at=T1 + 30, record='[ap:4NWM0T]',
                            by='Conductor -003', revision=1)
            cards.resume(ROOT, at=T1 + 40, halted_only=True)
        run(cards.write(wf, ROOT, by='Conductor -001', result='Waiting on Dan.', state='halted',
                        owed=[owed_item('O-CHOOSE', 'choose', action_kind='decision')]))
        notes.append(wf.children[0]['note'])
    assert notes[0] == notes[1]
    assert '**Stop**' not in notes[1] and '**Waits**' not in notes[1] and '**Milestones**' not in notes[1]


def test_delivery_resume_stamps_delivery_and_leaves_stop_alone(tmp_path):
    wf, cards = halted_card(tmp_path)
    calls = len(wf.calls)
    cards.typed_wait(ROOT, decision='D-0413', ref='[ap:FDRTH6]', since=T1 - 100, by='Docket')
    cards.stop(ROOT, at=T1, identity=['D-0413', card_key(int(T1))], since=T1, by='engine watch')
    before = cards.load(ROOT, strict=True)
    card = cards.resume(ROOT, at=T1 + 60, halted_only=True)          # a steer delivered to the halted Conductor
    assert (card['resumed_at'], card['resumed_how']) == (T1 + 60, 'delivery')
    assert (card['stop'], card['waits']) == (before['stop'], before['waits'])   # it ends nothing: the episode stays open
    assert card['stop']['ended'] is None and card['waits'][0]['ended'] is None
    assert len(wf.calls) == calls                                         # local only
    assert cards.resume(ROOT, at=T1 + 90, halted_only=True) is None       # unchanged occasions: no current halt, no stamp


def test_committed_card_ap_reuses_capture_when_root_inventory_is_late(tmp_path, monkeypatch):
    wf, cards = Workflowy(), store(tmp_path)
    run(cards.write(wf, ROOT, by='Manager', purpose='First purpose'))
    assert cards.load(ROOT)['card_ap'] == '[ap:CARD01]'
    wf.calls.clear()
    original_call, original_read = wf.call, wf.read_note
    addressed = []

    async def late_inventory(_wf, _root):
        return wf.root, []

    async def read(handle):
        addressed.append(handle)
        return await original_read(CARD if handle == '[ap:CARD01]' else handle)

    async def call(family, verb, params):
        params = deepcopy(params)
        if params.get('node_handle') == '[ap:CARD01]':
            addressed.append(params['node_handle'])
            params['node_handle'] = CARD
        return await original_call(family, verb, params)

    monkeypatch.setattr(pc, '_terrain', late_inventory)
    wf.read_note, wf.call = read, call
    updated = run(cards.write(wf, ROOT, by='Manager', purpose='Second purpose'))
    assert updated['purpose']['text'] == 'Second purpose'
    assert addressed and all(handle == '[ap:CARD01]' for handle in addressed)
    assert len(wf.children) == 1
    assert not any(verb == 'point.capture' for _, verb, _ in wf.calls)


def test_typed_report_reuse_keeps_creation_order_and_latest_opening_clock():
    report = {'report_ap': '[ap:RPT001]', 'title': 'Reused report', 'state': 'writing',
              'created_at': AT, 'landed_at': AT + 60, 'updated_at': None,
              'briefs': [{'seq': 1, 'opened_at': AT, 'opened_by': 'First writer'},
                         {'seq': 2, 'opened_at': AT + 900, 'opened_by': 'Next writer'}]}
    shown = pc.typed_card({'program': ROOT, 'kind': 'full', 'updated_at': AT},
                          reports=[report], owed=[])
    item = shown['reports']['items'][0]
    assert item['created_at'] == AT
    assert item['since'] == pc._stamp(AT + 900)[-5:]
    assert item['briefs'][1]['opened_by'] == 'Next writer'
    assert shown['reports']['at'] == AT + 900


def test_accepted_resume_stamps_accepted(tmp_path):
    clock = [AT + 120]
    wf, cards = halted_card(tmp_path, clock=lambda: clock[0])
    assert store(tmp_path / 'none').resume(OTHER) is None                 # unchanged occasions: no card, no stamp
    card = cards.resume(ROOT, at=T1)                                      # oc_launch --resume, or a follow-up line
    assert (card['resumed_at'], card['resumed_how']) == (T1, 'accepted')
    assert cards.resume(ROOT, at=T1 + 60)['resumed_how'] == 'accepted'    # it needs no current halt, as before
    # the kind always describes the stamp resumed_at holds
    clock[0] = wf.now = AT + 5000                                         # a newer halted Result
    run(cards.write(wf, ROOT, by='Conductor -001', result='Halted again.', state='halted'))
    stamped = lambda card: (card['resumed_at'], card['resumed_how'])      # noqa: E731
    assert stamped(cards.resume(ROOT, at=AT + 3000, halted_only=True)) == (AT + 3000, 'delivery')   # a newer stamp
    assert stamped(cards.resume(ROOT, at=AT + 3000)) == (AT + 3000, 'accepted')     # the same instant: accepted holds
    assert stamped(cards.resume(ROOT, at=AT + 3000, halted_only=True)) == (AT + 3000, 'accepted')
    assert stamped(cards.resume(ROOT, at=AT + 1000)) == (AT + 3000, 'accepted')     # an older stamp relabels nothing
    assert stamped(cards.resume(ROOT, at=AT + 4000, halted_only=True)) == (AT + 4000, 'delivery')
    assert stamped(cards.resume(ROOT, at=AT + 3500)) == (AT + 4000, 'delivery')


def test_typed_wait_upserts_by_decision_and_never_reopens(tmp_path):
    wf, cards = halted_card(tmp_path)
    calls = len(wf.calls)
    card = cards.typed_wait(ROOT, decision='D-0412', ref='[ap:FDRTH6]', since=T1, by='Docket')
    item = {'id': 'D-0412', 'decision': 'D-0412', 'wait_kind': 'decision', 'source': 'typed', 'ref': '[ap:FDRTH6]',
            'words': None, 'since': T1, 'anchor': 'next', 'ended': None, 'from': None}
    assert card['waits'] == [item] and cards.load(ROOT, strict=True)['waits'] == [item]
    before = stored(cards)
    cards.typed_wait(ROOT, decision='D-0412', ref='[ap:FDRTH6]', since=T1, by='Docket')
    assert stored(cards) == before                                        # an exact restatement writes nothing
    card = cards.typed_wait(ROOT, decision='D-0412', ref='[ap:FDRTH7]', since=T1 + 5, by='Docket')
    assert card['waits'] == [{**item, 'ref': '[ap:FDRTH7]', 'since': T1 + 5}]   # upserted in place: one item per decision
    card = cards.typed_wait(ROOT, decision='D-0414', ref='[ap:FDRTH8]', since=T1 + 9, by='Docket')
    assert [w['id'] for w in card['waits']] == ['D-0412', 'D-0414']
    ended = {'at': T2, 'why': 'applied', 'ref': '[ap:FDRTH7]'}
    card = cards.typed_wait(ROOT, decision='D-0412', ref='[ap:FDRTH7]', since=T1 + 5, by='Docket', ended=ended)
    assert card['waits'][0] == {**item, 'ref': '[ap:FDRTH7]', 'since': T1 + 5, 'ended': ended}
    before = stored(cards)
    with pytest.raises(ValueError, match='reopen'):
        cards.typed_wait(ROOT, decision='D-0412', ref='[ap:FDRTH7]', since=T1 + 5, by='Docket')
    assert stored(cards) == before                                        # never reopened
    assert len(wf.calls) == calls                                         # local only
    with pytest.raises(ValueError, match='card'):
        store(tmp_path / 'none').typed_wait(OTHER, decision='D-0412', ref='[ap:FDRTH6]', since=T1, by='Docket')


def test_typed_wait_refuses_a_legacy_key_or_an_unknown_reason(tmp_path):
    _, cards = halted_card(tmp_path)
    key = meta_rules.wait_key(CORE, 'quick_state', 'next', 'Choose?')
    cards.typed_wait(ROOT, decision='D-0412', ref='[ap:FDRTH6]', since=T1, by='Docket', from_key=key)
    before = stored(cards)
    for decision in ('', '   ', key, card_key(int(T1)), 'w:anything', None):          # a legacy key is never a decision
        with pytest.raises(ValueError):
            cards.typed_wait(ROOT, decision=decision, ref='[ap:FDRTH6]', since=T1, by='Docket')
    for why in ('answered', 'delivered', 'woke', None):                                # the five positive endings only
        with pytest.raises(ValueError):
            cards.typed_wait(ROOT, decision='D-0413', ref='[ap:FDRTH6]', since=T1, by='Docket',
                             ended={'at': T2, 'why': why, 'ref': None})
    for from_key in ('D-0001', 'w:ABC123:card:next:abc', 'w:nonsense', 7):              # not a legacy key
        with pytest.raises(ValueError):
            cards.typed_wait(ROOT, decision='D-0413', ref='[ap:FDRTH6]', since=T1, by='Docket', from_key=from_key)
    with pytest.raises(ValueError, match='from'):                                        # from never changes once set
        cards.typed_wait(ROOT, decision='D-0412', ref='[ap:FDRTH6]', since=T1, by='Docket',
                         from_key=meta_rules.wait_key(CORE, 'quick_state', 'next', 'Another?'))
    assert stored(cards) == before                                                      # every refusal wrote nothing


def test_milestone_requires_name_record_at_and_by_and_is_idempotent(tmp_path):
    wf, cards = halted_card(tmp_path)
    calls = len(wf.calls)
    good = dict(name='production-pass', on=SHA, at=T1, record='[ap:4NWM0T]', by='Conductor -003', revision=1)
    with pytest.raises(ValueError, match='card'):
        store(tmp_path / 'none').milestone(OTHER, **good)
    before = stored(cards)
    for bad in (dict(name=''), dict(name='   '), dict(by=''), dict(by=None), dict(record='4NWM0T'),
                dict(record='[ap:4nwm0t]'), dict(record='https://example.test/r/1'), dict(record=None),
                dict(at='soon'), dict(at=None), dict(at=True), dict(at=float('nan'))):
        with pytest.raises(ValueError):
            cards.milestone(ROOT, **{**good, **bad})
    assert stored(cards) == before                                        # every refusal wrote nothing
    card = cards.milestone(ROOT, **good)
    item = {'name': 'production-pass', 'on': SHA, 'at': T1, 'record': '[ap:4NWM0T]', 'by': 'Conductor -003',
            'source': 'typed', 'revision': 1}
    assert card['milestones'] == [item] and cards.load(ROOT, strict=True)['milestones'] == [item]
    before = stored(cards)
    assert cards.milestone(ROOT, **good)['milestones'] == [item]          # the same evidence again changes nothing
    assert stored(cards) == before
    assert cards.milestone(ROOT, name='seal-ready', on=None, at=T1, record='[ap:4NWM0T]', by='C')['milestones'] == [
        item, {'name': 'seal-ready', 'on': None, 'at': T1, 'record': '[ap:4NWM0T]', 'by': 'C', 'source': 'typed',
               'revision': None}]
    assert len(wf.calls) == calls                                         # local only


F1_CHILD = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import program_cards as pc
cards = pc.ProgramCards(sys.argv[2], sys.argv[3])
at, identity = float(sys.argv[4]), json.loads(sys.argv[5])
card = cards.stop('ABC123', at=at, identity=identity, since=None, by='engine watch')
print(json.dumps(card['stop']), flush=True)
'''


def test_stop_and_a_card_write_in_two_processes_lose_nothing(tmp_path):
    """F1 re-expressed for W4-B: the stop and the card write no longer share storage, so neither can lose the other by
    a lock order. The stop is one prog_records transaction (no program flock); the write is the Workflowy cache. Both
    orders leave one record carrying both the episode and the written Result."""
    wf, cards = halted_card(tmp_path)
    key = card_key(int(T1))

    def child(at):
        proc = subprocess.Popen([sys.executable, '-c', F1_CHILD, str(Path(pc.__file__).parent), str(cards.folder),
                                 str(cards.lock_dir), repr(at), json.dumps([key])],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(timeout=30)
        assert proc.returncode == 0, err
        return json.loads(out.strip().splitlines()[-1])

    first = child(T1)                                    # 1 · the stop lands first, then the card write carries it
    written = run(cards.write(wf, ROOT, by='Conductor -001', result='Waiting on Dan.', state='halted'))
    assert first == {'since': None, 'stops': 1, 'last_at': T1, 'anchor': int(T1), 'identity': [key], 'ended': None}
    assert written['stop'] == first and written['result']['text'] == 'Waiting on Dan.'
    # 2 · the write lands first, then a second stop counts on the same episode and the write's Result survives
    rewritten = run(cards.write(wf, ROOT, by='Conductor -001', result='Waiting on Dan, again.', state='halted'))
    second = child(T2)
    final = cards.load(ROOT, strict=True)
    assert second == {**first, 'stops': 2, 'last_at': T2}
    assert final['stop'] == second and final['result']['text'] == 'Waiting on Dan, again.'
    assert rewritten['stop'] == first


def test_stop_on_a_typed_only_identity_anchors_its_items_as_metadata(tmp_path):
    _, cards = halted_card(tmp_path)
    converted = meta_rules.wait_key(CORE, 'card', 'next', None)
    cards.typed_wait(ROOT, decision='D-0412', ref='[ap:FDRTH6]', since=T1 - 200, by='Docket', from_key=converted)
    cards.typed_wait(ROOT, decision='D-0413', ref='[ap:FDRTH7]', since=T1 - 100, by='Docket')
    cards.typed_wait(ROOT, decision='D-0499', ref='[ap:FDRTH9]', since=T1 - 50, by='Docket')   # not in this stop
    before = cards.load(ROOT, strict=True)['waits']
    assert [w['anchor'] for w in before] == ['next', 'next', 'next']
    card = cards.stop(ROOT, at=T1, identity=['D-0413', 'D-0412'], since=None, by='engine watch')   # nothing refused
    assert card['stop'] == {'since': None, 'stops': 1, 'last_at': T1, 'anchor': int(T1),
                            'identity': ['D-0412', 'D-0413'], 'ended': None}
    after = {w['id']: w for w in card['waits']}
    assert after['D-0412'] == {**before[0], 'anchor': int(T1)} and after['D-0412']['from'] == converted
    assert after['D-0413'] == {**before[1], 'anchor': int(T1)}            # id, decision, from and the rest unchanged
    assert after['D-0499'] == before[2]                                   # outside the identity: untouched


def test_stop_on_a_mixed_identity_shares_one_anchor_and_keeps_decision_ids(tmp_path):
    _, cards = halted_card(tmp_path)
    cards.typed_wait(ROOT, decision='D-0413', ref='[ap:FDRTH6]', since=T1 - 900, by='Docket')   # asked at the door: next
    at_next = card_key('next')
    before = stored(cards)
    for legacy in (at_next, card_key(int(T1) + 1)):                       # at next, or at another anchor: mixed
        with pytest.raises(ValueError, match='anchor'):
            cards.stop(ROOT, at=T1, identity=['D-0413', legacy], since=T1, by='engine watch')
    assert stored(cards) == before                                        # refused: nothing written
    first = meta_rules.reanchor(at_next, int(T1))
    card = cards.stop(ROOT, at=T1, identity=[first, 'D-0413'], since=T1, by='engine watch')
    assert card['stop'] == {'since': T1, 'stops': 1, 'last_at': T1, 'anchor': int(T1), 'identity': ['D-0413', first],
                            'ended': None}
    assert [(w['id'], w['decision'], w['anchor']) for w in card['waits']] == [('D-0413', 'D-0413', int(T1))]
    # a later episode: the legacy key arrives re-keyed, the decision id exactly as issued, re-anchored as metadata
    later = meta_rules.reanchor(first, int(T2))
    card = cards.stop(ROOT, at=T2, identity=['D-0413', later], since=T2, by='engine watch',
                      close={'at': T1 + 300, 'why': 'resumed', 'ref': ROOT})
    assert card['stop']['anchor'] == int(T2) and card['stop']['identity'] == ['D-0413', later]
    assert [(w['id'], w['decision'], w['from'], w['anchor']) for w in card['waits']] == [
        ('D-0413', 'D-0413', None, int(T2))]


def test_a_decision_written_beside_a_stop_joins_the_episode_at_its_next_stop(tmp_path):
    """F12: the Docket's typed_wait lands (no episode open: anchor next) just before the watch's stop opens an episode
    whose identity does not hold it yet; the flock serializes the two. The next stop whose identity holds the decision
    anchors it to that episode as metadata and refuses nothing; a decision kept at an earlier episode's anchor alike."""
    _, cards = halted_card(tmp_path)
    cards.typed_wait(ROOT, decision='D-0500', ref='[ap:FDRTH6]', since=T1 - 1, by='Docket')
    k1 = card_key(int(T1))
    card = cards.stop(ROOT, at=T1, identity=[k1], since=T1, by='engine watch')
    assert card['waits'][0]['anchor'] == 'next' and card['waits'][0]['id'] == 'D-0500'   # kept as recorded
    card = cards.stop(ROOT, at=T1 + 60, identity=[k1, 'D-0500'], since=None, by='engine watch')
    assert card['stop']['stops'] == 2 and card['stop']['identity'] == ['D-0500', k1]
    assert card['waits'][0] == {'id': 'D-0500', 'decision': 'D-0500', 'wait_kind': 'decision', 'source': 'typed',
                                'ref': '[ap:FDRTH6]', 'words': None, 'since': T1 - 1, 'anchor': int(T1), 'ended': None,
                                'from': None}
    # a decision written during that episode keeps its anchor when the next episode opens without it
    cards.typed_wait(ROOT, decision='D-0501', ref='[ap:FDRTH7]', since=T1 + 90, by='Docket')
    k2 = card_key(int(T2))
    cards.stop(ROOT, at=T2, identity=[k2], since=T2, by='engine watch', close={'at': T1 + 120, 'why': 'resumed',
                                                                              'ref': ROOT})
    assert {w['id']: w['anchor'] for w in cards.load(ROOT, strict=True)['waits']}['D-0501'] == int(T1)
    card = cards.stop(ROOT, at=T2 + 60, identity=['D-0501', k2], since=None, by='engine watch')   # nothing refused
    assert {w['id']: (w['decision'], w['anchor']) for w in card['waits']}['D-0501'] == ('D-0501', int(T2))


def test_typed_wait_records_its_anchor_from_from_key_else_the_open_episode_else_next(tmp_path):
    _, cards = halted_card(tmp_path)
    quick_at = meta_rules.wait_key(CORE, 'quick_state', 1796310000, 'Choose?')
    anchors = lambda card: {w['id']: w['anchor'] for w in card['waits']}   # noqa: E731
    card = cards.typed_wait(ROOT, decision='D-1', ref='[ap:FDRTH1]', since=T1, by='Docket')
    assert anchors(card)['D-1'] == 'next'                                 # no from_key, no episode: next
    card = cards.typed_wait(ROOT, decision='D-2', ref='[ap:FDRTH2]', since=T1, by='Docket', from_key=quick_at)
    assert anchors(card)['D-2'] == 1796310000 and card['waits'][1]['from'] == quick_at   # the key's, with no stop at all
    card = cards.typed_wait(ROOT, decision='D-3', ref='[ap:FDRTH3]', since=T1, by='Docket', from_key=card_key('next'))
    assert anchors(card)['D-3'] == 'next'
    cards.stop(ROOT, at=T1, identity=[card_key(int(T1))], since=T1, by='engine watch')
    card = cards.typed_wait(ROOT, decision='D-4', ref='[ap:FDRTH4]', since=T1 + 1, by='Docket')
    assert anchors(card)['D-4'] == int(T1)                                # the open episode's
    card = cards.typed_wait(ROOT, decision='D-5', ref='[ap:FDRTH5]', since=T1 + 2, by='Docket',
                            from_key=card_key('next'))
    assert anchors(card)['D-5'] == 'next'                                 # from_key first, even with an open episode
    card = cards.typed_wait(ROOT, decision='D-1', ref='[ap:FDRTH1]', since=T1, by='Docket', from_key=card_key(9))
    assert anchors(card)['D-1'] == 'next' and card['waits'][0]['from'] == card_key(9)   # an upsert never moves it
    before = stored(cards)
    for from_key in ('D-9', 'w:ABC123:quick_state:next:zz'):              # not a legacy key: refused
        with pytest.raises(ValueError):
            cards.typed_wait(ROOT, decision='D-6', ref='[ap:FDRTH6]', since=T1, by='Docket', from_key=from_key)
    assert stored(cards) == before


def test_milestone_keeps_a_new_at_or_revision_at_the_same_record(tmp_path):
    _, cards = halted_card(tmp_path)
    one = dict(name='production-pass', on=SHA, record='[ap:4NWM0T]')
    cards.milestone(ROOT, **one, at=T1, by='Conductor -003', revision=1)
    cards.milestone(ROOT, **one, at=T2, by='Conductor -003', revision=1)      # a later verification: new evidence
    card = cards.milestone(ROOT, **one, at=T2, by='Conductor -003', revision=2)   # against a newer revision: new evidence
    assert sorted((m['at'], m['revision']) for m in card['milestones']) == [(T1, 1), (T2, 1), (T2, 2)]
    before = stored(cards)
    for by in ('Conductor -003', 'Conductor -004'):                          # the same five again, from anyone
        assert cards.milestone(ROOT, **one, at=T2, by=by, revision=2)['milestones'] == card['milestones']
    assert stored(cards) == before                                         # an exact restatement changes nothing
