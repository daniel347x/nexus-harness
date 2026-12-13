"""P3 W2.4: one published cards revision, bounded pages and no request-side join."""
import scratch_settings  # Install an isolated Library before importing the pane.
from copy import deepcopy
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
import pane_program_cards
from engine.prog import ProgRecords, ensure as ensure_prog
from engine.store import Store


class Cards:
    def __init__(self, count, folder=None):
        self.values = {
            f'P{n:05d}': {
                'core': f'P{n:05d}', 'title': f'Program {n}', 'kind': 'quick',
                'purpose': {'text': f'A useful purpose for program {n}', 'at': 1},
                'result': {'text': 'Work remains', 'state': 'running', 'at': 1},
                'owed': {'items': []},
                'reports': {'items': [{'id': f'R{n:05d}', 'name': f'Report {n}'}]},
            }
            for n in range(count)
        }
        self.folder = folder
        self.reads = []

    def all(self, cores=None, *, room=None):
        self.reads.append(threading.current_thread().name)
        return deepcopy(self.values)


class Pins:
    def __init__(self, count):
        self.values = {f'program:P{n:05d}': {'pinned_at': n} for n in range(count)}

    def all(self):
        return deepcopy(self.values)


class Evidence:
    def __init__(self, pins, count):
        self.pins = pins
        self.rows = [{'program': f'P{n:05d}', 'live': True, 'last_at': 1000} for n in range(count)]
        self.sealed = {}
        self.reads = []

    def snapshot(self):
        self.reads.append(threading.current_thread().name)
        return deepcopy(self.rows), ()

    def ledger(self):
        self.reads.append(threading.current_thread().name)
        return deepcopy(self.sealed)


@pytest.fixture
def pane():
    store = Store.open()
    ensure_prog(store)
    ProgRecords(store).mark_migrated()
    from engine.prog import cards as cards_mod
    from engine.prog import reports as reports_mod
    from fixtures.w1_fixtures import T0
    cards_mod.CardsStore(store)
    reports_mod.ReportsStore(store)
    with store.write("prog") as tx:
        tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES ('migrated_at', ?)", (str(T0),))
    cards, pins = Cards(2000), Pins(2000)
    evidence = Evidence(pins, 2000)
    room = {}
    seals = {'sealed': {}, 'reopened': [], 'queue': None, 'scan_as_of': None}
    room_programs = {}
    import app_room_hub
    class _FixtureHub:
        def __init__(self):
            self._snap = app_room_hub.HubSnapshot(
                status='ready', prog_migrated=True, cards_migrated=True,
                cards_by_program=dict(cards.values),
                marks={'stars': app_room_hub.MarkKindSnapshot(entries=dict(pins.values))},
            )
        def snapshot(self):
            if threading.current_thread().name == 'program-cards-builder':
                self._snap = app_room_hub.HubSnapshot(
                    status='ready', prog_migrated=True, cards_migrated=True,
                    cards_by_program=cards.all(),
                    marks={'stars': app_room_hub.MarkKindSnapshot(entries=pins.all())},
                )
            return self._snap
    app_room_hub.set_hub(_FixtureHub())
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.program_cards, httpd.session_pins, httpd.session_universe = cards, pins, evidence
    # Base compatibility is test-only: the acceptance query itself must fail before the implementation.
    builder_type = getattr(pane_program_cards, 'SnapshotBuilder', None)
    builder = None
    if builder_type is not None:
        builder = builder_type(cards, pins, evidence, seals=lambda: deepcopy(seals),
                               programs=lambda: room_programs, interval=3600).start()
        httpd.program_card_snapshot = builder
        builder.refresh(wait=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    with patch.object(server.Handler, '_seal_block', lambda self: deepcopy(seals)):
        yield SimpleNamespace(httpd=httpd, cards=cards, pins=pins, evidence=evidence,
                              seals=seals, builder=builder, room_programs=room_programs)
    httpd.shutdown()
    httpd.server_close()
    thread.join(5)
    if builder is not None:
        builder.close()
    store.close()


def get(pane, **query):
    connection = http.client.HTTPConnection('127.0.0.1', pane.httpd.server_port, timeout=5)
    started = time.perf_counter()
    connection.request('GET', '/api/program-cards' + ('?' + urlencode(query) if query else ''))
    response = connection.getresponse()
    raw = response.read()
    elapsed = (time.perf_counter() - started) * 1000
    connection.close()
    return response.status, json.loads(raw), elapsed, len(raw)


def page_cores(answer):
    cores = set(answer.get('card_cores', ())) | set(answer.get('reports', ())) | set(answer.get('pauses', ()))
    cores.update(p['core'] for group in answer.get('groups', ()) for p in group['programs'])
    seals = answer.get('seals') or {}
    cores.update(seals.get('sealed', ()))
    cores.update(seals.get('reopened', ()))
    cores.update(row['core'] for row in (seals.get('queue') or {}).get('entries', ()))
    return cores


def test_unchanged_uses_the_marks_envelope(pane):
    status, first, _, _ = get(pane)
    assert status == 200
    assert isinstance(first.get('revision'), str), first.keys()
    with patch.object(pane.cards, 'all', side_effect=AssertionError('request scanned cards')), \
            patch.object(pane.evidence, 'snapshot', side_effect=AssertionError('request scanned evidence')), \
            patch.object(pane.evidence, 'ledger', side_effect=AssertionError('request read the ledger')), \
            patch.object(server.Handler, '_seal_block', side_effect=AssertionError('request rebuilt seals')):
        status, answer, elapsed, size = get(pane, rev=first['revision'])
    assert status == 200
    assert answer == {'schemaVersion': 1, 'revision': first['revision'], 'unchanged': True}
    assert elapsed <= 50
    print(f'Program cards unchanged: {elapsed:.3f} ms, {size} bytes, 2000 starred programs')


def test_full_read_pages_at_most_100_cores_including_metadata(pane):
    seen, programs, reports, revision, after = set(), [], {}, None, None
    while True:
        query = {'limit': 1000}
        if after is not None:
            query.update(rev=revision, after=after)
        status, answer, _, _ = get(pane, **query)
        assert status == 200, answer
        current = page_cores(answer)
        assert len(current) <= 100
        assert not seen & current
        seen.update(current)
        programs.extend(p['core'] for g in answer['groups'] for p in g['programs'])
        reports.update(answer['reports'])
        if revision is None:
            revision = answer['revision']
        assert answer['revision'] == revision
        after = answer['nextAfter']
        if after is None:
            break
    assert seen == set(pane.cards.values)
    assert programs == list(pane.cards.values)
    assert len(reports) == 2000


def test_no_evidence_scan_on_a_request_thread(pane):
    assert pane.builder is not None, 'the App needs its one snapshot builder'
    with patch.object(pane.cards, 'all', side_effect=AssertionError('request scanned cards')), \
            patch.object(pane.evidence, 'snapshot', side_effect=AssertionError('request scanned evidence')), \
            patch.object(pane.evidence, 'ledger', side_effect=AssertionError('request read the ledger')):
        assert get(pane, limit=7)[0] == 200
        status, single, _, _ = get(pane, core='P00003')
        assert status == 200
        assert single['program']['core'] == 'P00003'
    assert pane.cards.reads and all(name == 'program-cards-builder' for name in pane.cards.reads)
    assert pane.evidence.reads and all(name == 'program-cards-builder' for name in pane.evidence.reads)


def test_only_changed_cores_are_projected_and_quiet_laps_keep_the_revision(pane):
    assert pane.builder is not None
    revision = get(pane)[1]['revision']
    with patch.object(pane_program_cards, 'group', wraps=pane_program_cards.group) as project:
        pane.builder.refresh(wait=True)
        assert project.call_count == 0
        assert get(pane)[1]['revision'] == revision
        pane.cards.values['P00001']['title'] = 'The changed card'
        pane.pins.values['program:P00002']['mark'] = 'keep'
        pane.room_programs['P00003'] = {'turn_live': False, 'quiet_since': None, 'pause': None, 'lifecycle': None}
        pane.room_programs['P00004'] = {'turn_live': False, 'quiet_since': None, 'pause': None,
                                        'lifecycle': {'sealed': 'completed'}}
        pane.builder.refresh(wait=True)
        assert project.call_count == 4
    assert get(pane)[1]['revision'] != revision
    assert get(pane, core='P00001')[1]['program']['title'] == 'The changed card'


def test_seals_share_the_revision_and_their_programs_are_paged(pane):
    assert pane.builder is not None
    revision = get(pane)[1]['revision']
    pane.seals['sealed'] = {f'P{n:05d}': {'sealed_at': 7, 'outcome': 'completed'} for n in range(2000)}
    pane.builder.refresh(wait=True)
    status, answer, _, _ = get(pane, rev=revision, limit=3)
    assert status == 200
    assert answer['revision'] != revision
    assert len(page_cores(answer)) == 3
    assert set(answer['seals']['sealed']) == page_cores(answer)
    assert get(pane, rev=answer['revision'])[1]['unchanged'] is True


def test_a_changed_revision_restarts_a_walk_and_answers_cannot_mutate_the_publication(pane):
    assert pane.builder is not None
    first = get(pane, limit=2)[1]
    first['groups'][1]['programs'][0]['title'] = 'An accidental consumer mutation'
    assert get(pane, core='P00000')[1]['program']['title'] == 'Program 0'
    pane.cards.values['P00000']['title'] = 'A newer card'
    pane.builder.refresh(wait=True)
    status, next_page, _, _ = get(pane, rev=first['revision'], after=first['nextAfter'], limit=2)
    assert status == 200
    assert next_page['revision'] != first['revision']
    assert page_cores(next_page) == {'P00000', 'P00001'}


def test_one_builder_thread_per_instance(pane):
    assert pane.builder is not None
    thread = pane.builder.thread
    assert pane.builder.start() is pane.builder
    assert pane.builder.thread is thread
    assert thread.is_alive()


def test_invalid_page_parameters_keep_the_existing_schema_failure(pane):
    for query in ({'limit': 0}, {'limit': 'no'}, {'after': ''}, {'rev': ''}, {'core': 'P00000', 'after': 'P00001'}):
        assert get(pane, **query)[0] == 400


def test_progress_batches_typed_room_cards_without_local_prog_records(tmp_path, monkeypatch):
    """The two-argument progress caller answers from the AppRoomHub's typed cards snapshot in RAM."""
    import app_room_hub
    from engine.mark import MarkStore, schema as mark_schema
    from engine.meta import index as meta_index
    from engine.prog import cards as cards_mod
    from engine.prog import reports as reports_mod
    from program_cards import ProgramCards
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path))
    db_path = tmp_path / 'engine.sqlite3'
    store = Store.open(db_path)
    try:
        ensure_prog(store)
        ProgRecords(store).mark_migrated()
        meta_index.ensure(store)
        mark_schema.ensure(store)
        MarkStore(store).mark_migrated_for_test(ts=0)
        cards_mod.CardsStore(store)
        reports_mod.ReportsStore(store)
        with store.write('prog') as tx:
            tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES ('migrated_at', ?)", ('1.0',))
        cs = cards_mod.CardsStore(store)
        for n, core in enumerate(('PG0001', 'PG0002', 'PG0003')):
            cs.upsert_card(f'[ap:{core}]', kind='full', purpose_text='Work',
                           progress_text=f'~{n * 10}% · leg {n}', progress_at=1.0 + n,
                           progress_by='Conductor -001', updated_at=1.0 + n)
        cs.upsert_card('[ap:PG0003]', kind='full', progress_text='~20% · leg 2', updated_at=9.0)
    finally:
        store.close()
    hub = app_room_hub.AppRoomHub(db_path, cards=ProgramCards(tmp_path / 'cards', tmp_path / 'locks'), interval=3600)
    app_room_hub.set_hub(hub)
    assert hub._lap().status == 'ready', hub.snapshot().reasons
    reply = pane_program_cards.progress(None, ['PG0001', '[ap:PG0002]', 'PG0003', 'GONE01'])
    assert reply['schemaVersion'] == 1
    assert reply['progress'] == {'PG0001': {'text': '~0% · leg 0', 'at': 1.0, 'by': 'Conductor -001'},
                                 'PG0002': {'text': '~10% · leg 1', 'at': 2.0, 'by': 'Conductor -001'},
                                 'PG0003': {'text': '~20% · leg 2', 'at': 3.0, 'by': 'Conductor -001'}}
    assert reply['reports'] == {}


def test_card_follower_kinds_include_the_typed_card_facts():
    """AppRoomHub follows card, Owed, report and row writes alongside canonical program kinds."""
    import app_room_hub
    from engine.room import PROGRAM_CARD_EVENT_KINDS
    from engine.store import EVENT_KINDS
    kinds = app_room_hub.HUB_EVENT_KINDS
    for kind in ('prog.card_changed', 'prog.owed_changed', 'prog.report_changed', 'prog.row_changed'):
        assert kind in kinds, f'{kind} must refresh the cards projection'
    assert all(kind in EVENT_KINDS for kind in kinds)
    assert set(PROGRAM_CARD_EVENT_KINDS) <= set(kinds)
