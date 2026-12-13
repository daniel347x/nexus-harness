"""Actual-wire cards API, isolated stores and inert Workflowy; never the live pane.

The App's engine reads are the one App Room Hub publication: the fixture runs a real Hub over the
private migrated engine store the tests write (cards, stars, seal records), and a private immutable
publication for the builder. There is no Room follower, no direct pins/card read and no per-request
store open left to align with."""
import scratch_settings
from dataclasses import replace
import fcntl
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
from app_room_hub import AppRoomHub, set_hub
from engine.meta import index as meta_index
from engine.prog import ProgRecords, ensure as ensure_prog
from engine.store import Store
from pane_program_cards import SnapshotBuilder
from oc_pins import SessionPins
from program_cards import ProgramCards
from universe import UniverseEvidence
from _mark_store_fixture import scenario
from engine.store import Store


class CardsRoutes(unittest.TestCase):
    def test_departed_client_is_not_reported_as_a_broken_store(self):
        handler = object.__new__(server.Handler)
        handler.server = self.httpd
        handler.command = 'GET'
        with patch.object(handler, '_claude_origin'), \
                patch.object(handler, '_json', side_effect=BrokenPipeError('inert departed client')) as reply:
            handler._program_cards_route('/api/program-cards', '')
        self.assertTrue(handler.close_connection)
        self.assertEqual(reply.call_count, 1)
        self.assertEqual(reply.call_args.args[0], 200)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        # A private migrated engine store (mark tables, prog records, and typed cards) is the one source for
        # the real Hub: SessionPins writes star rows; the Hub publishes typed cards, stars, seals and pauses in RAM.
        self.monkey = pytest.MonkeyPatch()
        self.addCleanup(self.monkey.undo)
        self.engine_path, settings = scenario(Path(self.temp.name), self.monkey)
        from engine.prog import cards as cards_mod
        from engine.prog import reports as reports_mod
        self.engine = Store.open(self.engine_path)
        ensure_prog(self.engine)
        ProgRecords(self.engine).mark_migrated()
        meta_index.ensure(self.engine)
        self.cards_store = cards_mod.CardsStore(self.engine)
        self.reports_store = reports_mod.ReportsStore(self.engine)
        with self.engine.write('prog') as tx:
            tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES ('migrated_at', ?)", ('1.0',))
        self.path = Path(settings.mark_path('stars'))
        self.assertNotIn('ManagerLibrary', settings.library_dir)
        self.pins = SessionPins(self.path, settings.mark_lock('stars'), clock=lambda: 1234.5)
        self.cards = ProgramCards(settings.mark_path('cards'), settings.mark_lock('cards'))
        self.ledger = {}
        self.evidence = UniverseEvidence(settings=settings, pins=self.pins, ledger=lambda: self.ledger)
        # Room.programs' canonical per-core answer (turn_live, quiet_since, pause, lifecycle), stubbed here.
        self.room_programs = {}
        self.hub = AppRoomHub(self.engine_path, cards=self.cards, interval=3600)
        set_hub(self.hub)
        self.assertTrue(self.hub._lap().status == 'ready', self.hub.snapshot().reasons)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.session_pins = self.pins
        self.httpd.program_cards = self.cards
        self.httpd.session_universe = self.evidence
        self.calls = []
        self.httpd.glimpse_client_factory = self.client
        # The route no longer joins the whole store. Publish through its one production builder, and explicitly
        # advance the Hub and that fixture writer after each test's direct store edits.
        self.builder = SnapshotBuilder(self.cards, self.pins, self.evidence, interval=3600,
                                       programs=lambda: self.room_programs).start()
        self.httpd.program_card_snapshot = self.builder
        self.refresh()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)

    def refresh(self):
        """Publish this test's direct writes, then rebuild the cards answer from that publication."""
        self.assertTrue(self.hub._lap().status == 'ready', self.hub.snapshot().reasons)
        self.builder.refresh(wait=True)

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self.builder.close()
        self.hub.stop()
        self.engine.close()
        self.temp.cleanup()

    def client(self):
        raise AssertionError('a local read contacted Workflowy')

    def request(self, route='/api/program-cards', method='GET', data=None, headers=None, raw=None, refresh=None):
        if refresh is None:
            refresh = route.split('?', 1)[0].startswith('/api/program-cards')
        if refresh:
            self.refresh()
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
        body = raw if raw is not None else json.dumps(data).encode() if data is not None else None
        fields = {'Content-Type': 'application/json'} if body is not None else {}
        fields.update(headers or {})
        connection.request(method, route, body=body, headers=fields)
        response = connection.getresponse()
        reply = response.status, json.loads(response.read())
        self.assertIsNone(response.getheader('Access-Control-Allow-Origin'))
        connection.close()
        return reply

    def seed(self, core, result='done', owed=(), starred=True, progress=None, reports=None, progress_at=None):
        at = time.time() - 1200
        handle = f'[ap:{core}]'
        self.cards_store.upsert_card(
            handle, kind='quick',
            purpose_text='A useful purpose 雪', purpose_rev=1, purpose_why='initial',
            purpose_at=at, purpose_by='fixture',
            progress_text=progress,
            progress_at=(at if progress_at is None else progress_at) if progress is not None else None,
            progress_by='Conductor -001' if progress is not None else None,
            result_text='A useful result' if result else None,
            result_state=result, result_at=at if result else None, result_by='fixture' if result else None,
            updated_at=at)
        for n, item in enumerate(owed or ()):
            if isinstance(item, dict):
                values = dict(item)
            else:
                owner, _, text = str(item).partition(':')
                names = {'Dan': ('dan',), 'Manager': ('manager',), 'Conductor': ('conductor',)}
                values = {'owed_id': f'ow-{n}', 'action_kind': 'action',
                          'text': text.strip() or str(item), 'owners': names.get(owner.strip(), ('dan',))}
            self.cards_store.put_owed(handle, values.pop('owed_id', f'ow-{n}'),
                                      action_kind=values.pop('action_kind', 'action'),
                                      text=values.pop('text'),
                                      owners=values.pop('owners', ('dan',)),
                                      state=values.pop('state', 'open'), now=at, **values)
        for n, item in enumerate(reports or ()):
            if 'id' not in item:
                continue  # folded/hand-edited note lines have no typed row; the report index is typed-only now
            report_ap = f"[ap:{item['id']}]"
            self.reports_store.open_report(report_ap, title=item.get('name') or item['id'],
                                           home_program=handle, now=at + n)
            if item.get('address'):
                self.reports_store.land_report(report_ap, artifact_path=f"reports/{item['id']}/index.html",
                                               html_sha256='a' * 64, now=at + n)
        if starred:
            self.pins.set('program:' + core)
        return self.cards.load(core)

    def single(self, core='CARD01', fresh=False):
        code, data = self.request(f'/api/program-cards?core={core}' + ('&fresh=1' if fresh else ''))
        self.assertEqual(code, 200, data)
        return data

    def change(self, action, **args):
        return self.request('/api/program-cards/' + action, 'POST', {'schemaVersion': 1, **args})

    def test_local_groups_and_order_include_every_favorite(self):
        self.seed('CARD01', 'halted')
        self.seed('CARD02', None)
        self.seed('CARD03')
        self.pins.set('program:CARD04')
        self.seed('CARD05', starred=False)
        self.pins.set('session:opencode:ses_fixture')
        code, data = self.request()
        self.assertEqual(code, 200)
        # U03: the card rule's fifth group, Paused, after Running (none paused here: Program Core reads no pause)
        self.assertEqual([g['key'] for g in data['groups']], ['needs_you', 'running', 'paused', 'forgettable', 'unjudged'])
        self.assertEqual([[p['core'] for p in g['programs']] for g in data['groups']], [['CARD01'], ['CARD02'], [], ['CARD03'], ['CARD04']])
        self.assertCountEqual(data['card_cores'], ['CARD01', 'CARD02', 'CARD03', 'CARD05'])
        self.assertEqual(data['groups'][4]['programs'][0]['purpose'], None)
        self.assertEqual(self.single('CARD05')['program']['starred'], False)
        self.assertIsInstance(data['as_of'], float)

    def test_no_evidence_is_unknown_not_a_dead_program(self):
        self.seed('CARD01', None)
        program = self.single()['program']
        self.assertEqual((program['live'], program['group']), (None, 'running'))
        self.evidence.publish_idle('claude', {'CARD01': 1}, time.time() * 1000)
        self.assertEqual(self.single()['program']['live'], None, 'slow activity alone is not liveness')

    def test_progress_is_one_batched_typed_read_of_the_listed_cores(self):
        first = self.seed('CARD01', progress='~40% · the App')
        self.seed('CARD02', progress='two lines underway', starred=False)
        self.seed('CARD03', result=None)
        self.refresh()  # publish the seeded cards once; the route itself must neither rescan nor reload
        with patch.object(self.cards, 'all', side_effect=AssertionError('progress scanned all cards')), \
             patch.object(self.cards, 'load', side_effect=AssertionError('progress reloaded one card')):
            code, answer = self.request('/api/program-cards/progress?cores=CARD01,CARD03,CARD04,%5Bap:CARD01%5D',
                                        refresh=False)
            self.assertEqual(code, 200, answer)
            self.assertEqual(answer['schemaVersion'], 1)
            self.assertIsInstance(answer['as_of'], float)
            self.assertEqual(answer['progress'], {'CARD01': first['progress']})
            code, answer = self.request('/api/program-cards/progress?cores=CARD02', refresh=False)
            self.assertEqual((code, answer['progress']['CARD02']['text']), (200, 'two lines underway'))
            code, answer = self.request('/api/program-cards/progress?cores=', refresh=False)
            self.assertEqual((code, answer['progress']), (200, {}))
        self.assertEqual(self.calls, [])

    def test_progress_schema_and_method(self):
        too_many = ','.join(f'P{i:05d}' for i in range(65))
        for query in ('', 'cores=bad', 'cores=CARD01,', 'cores=CARD01&other=1',
                      'cores=CARD01&cores=CARD02', 'other=', 'cores=' + too_many):
            code, answer = self.request('/api/program-cards/progress?' + query)
            self.assertEqual((code, answer['status']), (400, 'schema'), query)
        self.assertEqual(self.request('/api/program-cards/progress?cores=CARD01', 'POST')[0], 405)

    def typed_snapshot(self):
        return {table: [dict(row) for row in self.engine.read(f'SELECT * FROM {table}')]
                for table in ('prog_cards', 'prog_owed', 'prog_reports')}

    def test_reports_are_typed_and_share_both_answers_without_more_reads_or_writes(self):
        items = [{'id': f'RPT{i:03d}', 'name': f'Report {i}',
                  'address': f'https://example.invalid/r/RPT{i:03d}/',
                  'created_at': 1768470896 + i} for i in range(1, 13)]
        first = self.seed('CARD01', result=None, progress='~40% · the App', reports=items)
        old = self.seed('CARD02', result=None, starred=False,
                        reports=[{**items[0], 'id': 'RPT900'}])
        self.seed('CARD03', result=None)
        typed_before = self.typed_snapshot()
        self.refresh()  # the one scan that publishes every seeded card
        with patch.object(self.cards, 'all', wraps=self.cards.all) as scan:
            code, answer = self.request(refresh=False)
            self.assertEqual(scan.call_count, 0, 'the answer reuses the published Hub card snapshot')
        self.assertEqual(code, 200, answer)
        entry = next(p for g in answer['groups'] for p in g['programs'] if p['core'] == 'CARD01')
        self.assertEqual(entry['reports'], first['reports'])
        self.assertEqual([item['id'] for item in answer['reports']['CARD01'][:10]],
                         [f'RPT{i:03d}' for i in range(12, 2, -1)])
        self.assertEqual(answer['reports']['CARD01'][-1], {'earlier': 2})
        self.assertEqual([item['id'] for item in answer['reports']['CARD02']], ['RPT900'])
        self.assertEqual(self.single('CARD02')['program']['reports'], old['reports'])
        self.assertIsNone(self.single('CARD03')['program']['reports'])
        with patch.object(self.cards, 'all', side_effect=AssertionError('progress scanned all cards')), \
             patch.object(self.cards, 'load', side_effect=AssertionError('progress reloaded one card')):
            code, answer = self.request('/api/program-cards/progress?cores=CARD01,CARD02,CARD03,GONE01',
                                        refresh=False)
        self.assertEqual(code, 200, answer)
        self.assertEqual(answer['reports'], {'CARD01': first['reports']['items'], 'CARD02': old['reports']['items']})
        self.assertEqual(answer['progress'], {'CARD01': first['progress']})
        self.assertEqual(self.request('/api/program-cards/progress?cores=')[1]['reports'], {})
        self.assertEqual(self.typed_snapshot(), typed_before)
        self.assertEqual(self.calls, [])

    def test_favorites_and_single_entries_carry_progress(self):
        card = self.seed('CARD01', progress='~40%')
        code, answer = self.request()
        self.assertEqual(code, 200)
        entry = next(p for group in answer['groups'] for p in group['programs'])
        self.assertEqual(entry['progress'], card['progress'])
        self.assertEqual(self.single()['program']['progress'], card['progress'])

    def test_old_finished_progress_is_displayed_done_without_rewriting_typed_history(self):
        progress_at = time.time() - 1260
        card = self.seed('CARD01', progress='~98% · report remains', progress_at=progress_at)
        raw_progress = {'text': '~98% · report remains', 'at': progress_at, 'by': 'Conductor -001'}
        expected = {'text': '100% · done — A useful result', 'at': card['result']['at'], 'by': card['result']['by']}
        typed_before = self.typed_snapshot()
        code, answer = self.request('/api/program-cards/progress?cores=CARD01')
        self.assertEqual((code, answer['progress']['CARD01']), (200, raw_progress))
        self.assertEqual(self.single()['program']['progress'], expected)
        code, answer = self.request()
        self.assertEqual(code, 200)
        self.assertEqual(next(p for g in answer['groups'] for p in g['programs'])['progress'], expected)
        self.assertEqual(self.typed_snapshot(), typed_before)
        self.assertEqual(self.calls, [])

        # The store's resume rule, not a route-specific override, exposes resumed work through the
        # builder's typed ProgramCards.all merge; the progress route reads the typed row directly.
        self.cards.resume('CARD01', at=card['result']['at'] + 1)
        self.assertEqual(self.single()['program']['progress'], raw_progress)
        code, answer = self.request('/api/program-cards/progress?cores=CARD01')
        self.assertEqual((code, answer['progress']['CARD01']), (200, raw_progress))

    def test_bare_done_progress_gets_a_result_excerpt_in_the_cards_route(self):
        card = self.seed('CARD01', progress='100% · done')
        raw_progress = {'text': '100% · done', 'at': card['progress']['at'], 'by': card['progress']['by']}
        expected = {**raw_progress, 'text': '100% · done — A useful result'}
        typed_before = self.typed_snapshot()
        code, answer = self.request('/api/program-cards/progress?cores=CARD01')
        self.assertEqual((code, answer['progress']['CARD01']), (200, raw_progress))
        self.assertEqual(self.single()['program']['progress'], expected)
        self.assertEqual(self.typed_snapshot(), typed_before)
        self.assertEqual(self.calls, [])

    def test_known_quiet_grace_and_live_join_both_backends(self):
        self.seed('CARD01', None)
        self.room_programs['CARD01'] = {'turn_live': False, 'quiet_since': time.time() - 601,
                                        'pause': None, 'lifecycle': None}
        self.assertEqual(self.single()['program']['reason'], 'stuck')
        self.room_programs['CARD01'] = {'turn_live': True, 'quiet_since': None,
                                        'pause': None, 'lifecycle': None}
        self.assertEqual((self.single()['program']['group'], self.single()['program']['live']), ('running', True))

    def test_completed_seal_is_input_not_a_short_circuit(self):
        self.seed('CARD01', owed=['Dan: decide'])
        self.ledger['CARD01'] = {'sealed_at': 1}
        self.assertEqual(self.single()['program']['reason'], 'owed')
        self.pins.set('program:CARD02')
        self.ledger['CARD02'] = {'sealed_at': 1}
        self.room_programs['CARD02'] = {'turn_live': False, 'quiet_since': None, 'pause': None,
                                        'lifecycle': {'sealed': 'completed'}}
        self.assertEqual(self.single('CARD02')['program']['group'], 'forgettable')

    def test_typed_card_seal_request_decides_the_passive_group_not_the_canonical_echo(self):
        """The typed Card Seal part (and typed ledger line) own seal_requested; Room's lifecycle echoes nothing usable."""
        at = time.time() - 100
        self.cards_store.upsert_card(
            '[ap:CARD01]', kind='quick', purpose_text='Work', purpose_rev=1, purpose_at=at, purpose_by='fixture',
            result_text='A useful result', result_state='done', result_at=at, result_by='fixture', updated_at=at,
            seal_request={'why': 'done and nothing owed: please seal', 'at': at, 'by': 'fixture'})
        self.pins.set('program:CARD01')
        # The canonical lifecycle's request is a stale mirror echo; here it says nothing was asked.
        self.room_programs['CARD01'] = {'turn_live': False, 'quiet_since': None, 'pause': None, 'status': 'done',
                                        'lifecycle': {'sealed': None, 'seal_requested': None}}
        program = self.single()['program']
        self.assertEqual((program['group'], program['reason']), ('forgettable', 'done; seal requested'))
        # A seal line (a reopened one carries its sealed_at too) fulfils the unchanged typed request
        # while `sealed` stays None, so the publication must reproject on the request alone.
        self.ledger['CARD01'] = {'sealed_at': int((at + 1) * 1000), 'seal': '[ap:SEAL01]', 'state': 'reopened'}
        program = self.single()['program']
        self.assertEqual((program['group'], program['reason']), ('forgettable', 'done; nothing owed'))
        self.ledger.pop('CARD01', None)
        # Canonical Room proves the seal through its pointer while the typed ledger has no line: the
        # overlay reads that outcome as the seal fact, so the unchanged request is fulfilled, never
        # reported as still waiting for a seal.
        self.room_programs['CARD01'] = {'turn_live': False, 'quiet_since': None, 'pause': None, 'status': 'done',
                                        'lifecycle': {'sealed': 'completed', 'seal': '[ap:SEAL01]',
                                                      'sealed_at': at + 1}}
        program = self.single()['program']
        self.assertEqual((program['group'], program['reason']), ('forgettable', 'done; nothing owed'))
        # The typed request withdrawn, while the canonical echo still claims one: typed truth wins.
        self.cards_store.upsert_card('[ap:CARD01]', kind='quick', seal_request=None, updated_at=time.time())
        self.room_programs['CARD01'] = {'turn_live': False, 'quiet_since': None, 'pause': None, 'status': 'done',
                                        'lifecycle': {'sealed': None, 'seal_requested': {
                                            'by': 'stale mirror', 'at': at - 5000, 'why': 'old', 'fulfilled': False}}}
        program = self.single()['program']
        self.assertEqual((program['group'], program['reason']), ('forgettable', 'done; nothing owed'))

    def test_fresh_is_a_typed_read_and_never_contacts_workflowy(self):
        self.seed('CARD01', progress='~40% · typed truth')
        import inspect
        original = Store.reader
        def traced(*args, **kwargs):
            assert any(frame.function == "_io" and frame.filename.endswith("app_room_hub.py")
                       for frame in inspect.stack()), "fresh opened an engine reader outside AppRoomHub"
            return original(*args, **kwargs)
        with patch.object(Store, "reader", side_effect=traced):
            data = self.single(fresh=True)
        self.assertEqual(data['fresh_status'], 'checked')
        self.assertEqual(data['program']['progress']['text'], '~40% · typed truth')
        self.assertEqual(self.calls, [])

    def test_clear_group_clears_only_forgettable_never_seals(self):
        self.seed('CARD01')
        self.seed('CARD02', 'halted')
        self.pins.set('session:opencode:ses_fixture')
        code, data = self.change('clear', group='forgettable')
        self.assertEqual((code, data['cleared']), (200, [{'core': 'CARD01', 'pinned_at': 1234.5}]))
        self.assertEqual(set(self.pins.all()), {'program:CARD02', 'session:opencode:ses_fixture'})
        self.assertEqual(self.ledger, {})
        self.assertIsNotNone(self.cards.load('CARD01'))

    def test_clear_explicit_cores_is_exact_even_if_group_changed(self):
        self.seed('CARD01', 'halted')
        self.seed('CARD02')
        code, data = self.change('clear', cores=['CARD01', 'CARD01', 'GONE01'])
        self.assertEqual((code, [r['core'] for r in data['cleared']]), (200, ['CARD01']))
        self.assertIn('program:CARD02', self.pins.all())

    def test_restore_retains_timestamp_mark_fields_and_respects_a_restar(self):
        self.seed('CARD01')
        self.seed('CARD02')
        self.pins.mark('program:CARD01', 'keep')
        entries = self.pins.remove_many(['program:CARD01', 'program:CARD02'])
        entries['program:CARD01']['extra'] = {'雪': [1, None]}
        entries['program:CARD02']['extra'] = ['preserved']
        self.pins.restore(entries)
        old = self.pins.all()
        code, data = self.change('clear', cores=['CARD01', 'CARD02'])
        self.assertEqual(code, 200)
        self.assertEqual(data['cleared'], [{'core': key.split(':')[1], **entry} for key, entry in old.items()])
        self.assertEqual(data['pins'], {})
        self.pins.clock = lambda: 9999
        code, reply = self.request('/api/pins', 'POST', {'schemaVersion': 1, 'key': 'program:CARD02', 'pinned': True})
        self.assertEqual((code, reply['pins']), (200, {'program:CARD02': old['program:CARD02']}))
        self.pins.mark('program:CARD02', 'keep')  # Undo must not clobber this newer active edit.
        code, restored = self.change('restore', cleared=data['cleared'])
        self.assertEqual(code, 200)
        self.assertEqual(self.pins.get('program:CARD01'), old['program:CARD01'])
        self.assertEqual(self.pins.get('program:CARD02'), {**old['program:CARD02'], 'mark': 'keep'})
        self.assertEqual([p['core'] for p in restored['restored']], ['CARD01'])

    def test_clear_undo_without_restar_restores_every_field(self):
        self.seed('CARD01')
        self.pins.mark('program:CARD01', 'keep')
        original = self.pins.all()
        code, cleared = self.change('clear', cores=['CARD01'])
        self.assertEqual((code, cleared['pins']), (200, {}))
        code, reply = self.change('restore', cleared=cleared['cleared'])
        self.assertEqual((code, reply['pins']), (200, original))
        self.assertEqual(reply['restored'], cleared['cleared'])
        self.assertEqual(self.pins.retained(['program:CARD01']), {})  # the mark store keeps no cleared program star after Undo

    def test_off_on_and_clear_restar_return_card_order_and_leave_typed_text_untouched(self):
        for core, at in [('CARD03', 30), ('CARD02', 10), ('CARD01', 10)]:
            self.pins.clock = lambda at=at: at
            self.seed(core)
            self.pins.mark('program:' + core, 'keep')
        original = self.pins.all()
        typed = self.typed_snapshot()

        def ordered():
            code, data = self.request()
            self.assertEqual(code, 200)
            return [p['core'] for g in data['groups'] for p in g['programs']]

        expected = ['CARD01', 'CARD02', 'CARD03']
        self.assertEqual(ordered(), expected)
        for clear in (False, True):
            for core in expected:
                key = 'program:' + core
                if clear:
                    self.assertEqual(self.change('clear', cores=[core])[0], 200)
                else:
                    self.assertEqual(self.request('/api/pins', 'POST', {'schemaVersion': 1, 'key': key, 'pinned': False})[0], 200)
                self.assertEqual(ordered(), [c for c in expected if c != core])
                single = self.single(core)['program']
                self.assertEqual((single['starred'], single['mark'], single['group']), (False, None, 'forgettable'))
                self.httpd.session_pins = SessionPins(self.path, clock=lambda: 9999)
                code, reply = self.request('/api/pins', 'POST', {'schemaVersion': 1, 'key': key, 'pinned': True})
                self.assertEqual((code, reply['pins']), (200, original))
                self.assertEqual(ordered(), expected)
        self.assertEqual(self.typed_snapshot(), typed)
        self.assertEqual(self.ledger, {})

    def test_malformed_queries_and_methods(self):
        for q in ('fresh=1', 'core=', 'core=bad', 'core=CARD01&core=CARD02', 'core=CARD01&fresh=0', 'core=CARD01&x=1'):
            self.assertEqual(self.request('/api/program-cards?' + q)[0], 400, q)
        for route, method, code in (('/api/program-cards', 'POST', 405), ('/api/program-cards/clear', 'GET', 405),
                                     ('/api/program-cards/restore', 'PUT', 405), ('/api/program-cards/missing', 'GET', 404)):
            self.assertEqual(self.request(route, method)[0], code)

    def test_malformed_bodies_are_atomic(self):
        self.seed('CARD01')
        for action, body in [('clear', {'schemaVersion': True, 'cores': ['CARD01']}), ('clear', {'schemaVersion': 1, 'group': 'needs_you'}),
                             ('clear', {'schemaVersion': 1, 'cores': ['CARD01', 'bad']}), ('clear', {'schemaVersion': 1, 'cores': 'CARD01'}),
                             ('clear', {'schemaVersion': 1, 'cores': ['CARD01'], 'operationId': ''}),
                             ('clear', {'schemaVersion': 1, 'cores': ['CARD01'], 'operationId': 7}),
                             ('restore', {'schemaVersion': 1, 'cleared': [{'core': 'CARD02', 'pinned_at': 1}, {'core': 'CARD03'}]}),
                             ('restore', {'schemaVersion': 1, 'cleared': [None]}), ('restore', {'schemaVersion': 1, 'cleared': 'bad'})]:
            self.assertEqual(self.request('/api/program-cards/' + action, 'POST', body)[0], 400, body)
        self.assertEqual(set(self.pins.all()), {'program:CARD01'})
        self.assertEqual(self.request('/api/program-cards/clear', 'POST', raw=b'not json')[0], 400)

    def test_clear_names_its_operation_and_a_lost_reply_reconciles_exactly(self):
        self.seed('CARD01')
        self.pins.mark('program:CARD01', 'keep')
        removed = self.pins.remove_many(['program:CARD01'])
        removed['program:CARD01']['note'] = 'why it matters'
        self.pins.restore(removed)
        original = self.pins.all()
        code, first = self.change('clear', cores=['CARD01'], operationId='cards-op-7')
        self.assertEqual(code, 200)
        self.assertEqual(first['operationId'], 'cards-op-7')
        self.assertEqual(first['cleared'], [{'core': 'CARD01', **original['program:CARD01']}])
        self.assertEqual(first['reconciled'], [])
        # The reply to that clear was lost; the client repeats the same operation.
        code, retry = self.change('clear', cores=['CARD01'], operationId='cards-op-7')
        self.assertEqual(code, 200)
        self.assertEqual(retry['operationId'], 'cards-op-7')
        self.assertEqual(retry['cleared'], [])
        self.assertEqual(retry['reconciled'], [{'core': 'CARD01', **original['program:CARD01']}])  # exact Undo evidence
        code, restored = self.change('restore', cleared=retry['reconciled'], operationId='cards-op-7')
        self.assertEqual(code, 200)
        self.assertEqual(restored['operationId'], 'cards-op-7')
        self.assertEqual(restored['restored'], retry['reconciled'])
        self.assertEqual(self.pins.all(), original)
        self.assertEqual(self.pins.retained(['program:CARD01']), {})  # the mark store keeps no cleared program star after Undo

    def test_clear_without_an_operation_id_gets_a_server_name(self):
        self.seed('CARD01')
        code, reply = self.change('clear', cores=['CARD01'])
        self.assertEqual(code, 200)
        self.assertIsInstance(reply['operationId'], str)
        self.assertTrue(reply['operationId'])
        self.assertEqual(reply['reconciled'], [])

    def test_cards_clear_plus_a_concurrent_mark_write_both_land(self):
        import marks
        self.seed('CARD01')
        self.seed('CARD02')
        marks_httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        marks_httpd.marks = marks.Registry({'stars': marks.StarsKind(self.pins)})
        thread = threading.Thread(target=marks_httpd.serve_forever, daemon=True)
        thread.start()

        def stop_marks_httpd():
            marks_httpd.shutdown()
            marks_httpd.server_close()
            thread.join()
        self.addCleanup(stop_marks_httpd)
        errors = []

        def mark_write():
            try:
                connection = http.client.HTTPConnection('127.0.0.1', marks_httpd.server_address[1], timeout=10)
                body = json.dumps({'schemaVersion': 1, 'operationId': 'race-1',
                                   'set': {'program:CARD03': {}}}).encode()
                connection.request('POST', '/api/marks/stars', body=body, headers={'Content-Type': 'application/json'})
                status = connection.getresponse().status
                connection.close()
                assert status == 200, status
            except BaseException as error:  # noqa: BLE001
                errors.append(error)

        worker = threading.Thread(target=mark_write)
        worker.start()
        code, cleared = self.change('clear', cores=['CARD01'])
        worker.join(10)
        self.assertEqual((code, errors), (200, []))
        self.assertEqual(self.pins.all(), {'program:CARD02': {'pinned_at': 1234.5},
                                           'program:CARD03': {'pinned_at': 1234.5}})  # no lost update
        self.assertEqual([row['core'] for row in cleared['cleared']], ['CARD01'])

    def test_same_origin_and_loopback_without_origin(self):
        self.assertEqual(self.request()[0], 200)
        for route in ('/api/program-cards', '/api/program-cards?core=CARD01',
                      '/api/program-cards/progress?cores=CARD01', '/api/program-cards/clear', '/api/program-cards/restore'):
            self.assertEqual(self.request(route, headers={'Origin': 'https://foreign.invalid'})[0], 403)
            self.assertEqual(self.request(route, 'OPTIONS')[0], 403)
        self.assertEqual(self.request('/api/program-cards/clear', 'POST', {'schemaVersion': 1, 'cores': []}, {'Content-Type': 'text/plain'})[0], 403)

    # ------------------------------------------------------------------ U03 P4: the pause

    @staticmethod
    def paused(**overrides):
        """One Program Core-shaped pause, as program_cards.pauses / meta.program(p).pause gives it."""
        pause = {'in_force': True, 'since': 1796400000.0, 'by': 'Dan', 'via': 'app:desktop', 'why': None,
                 'ref': None, 'ended': None, 'underlying': 'done'}
        pause.update(overrides)
        return pause

    @staticmethod
    def card_entry(answer, core):
        return next(p for group in answer['groups'] for p in group['programs'] if p['core'] == core)

    def test_u03_cards_answer_carries_pauses_beside_seals_and_the_paused_group(self):
        self.seed('PAUS01', 'halted')
        self.seed('PLAI01')
        pause = self.paused(underlying='halted', ref='[ap:PAUS01]')
        # Room.programs carries the canonical pause (Conductor -041 assigns the key to F2-B; stubbed here).
        self.room_programs['PAUS01'] = {'turn_live': False, 'quiet_since': None,
                                        'pause': dict(pause), 'lifecycle': None}
        code, data = self.request()
        self.assertEqual(code, 200, data)
        self.assertEqual(data['pauses'], {'PAUS01': {'since': 1796400000.0, 'by': 'Dan', 'via': 'app:desktop',
                                                     'why': None, 'underlying': 'halted'}})
        self.assertIn('seals', data)             # beside the existing seal block, never instead of it
        entry = self.card_entry(data, 'PAUS01')
        self.assertEqual(entry['group'], 'paused')
        self.assertTrue(entry['reason'].startswith('paused since '), entry['reason'])
        self.assertIn(' · halted', entry['reason'])          # its question waits on its card
        # The ?core= form carries the same block beside seals too.
        code, single = self.request('/api/program-cards?core=PAUS01')
        self.assertEqual(code, 200, single)
        self.assertEqual(single['pauses'], data['pauses'])
        self.assertEqual((single['program']['group'], single['program']['reason']), (entry['group'], entry['reason']))
        self.assertEqual(self.calls, [])         # a pause never costs a Workflowy read

    def test_u03_cards_drop_an_ended_or_unreadable_pause_and_leave_the_rest_exactly_as_before(self):
        self.seed('DONE01')
        self.seed('UNKN01')
        code, before = self.request()
        self.assertEqual(code, 200, before)
        ended = self.paused(in_force=False, ended={'by': 'unpause', 'at': 1796500000.0})
        unknown = {'unknown': 'its program_pause block is doubled'}
        self.room_programs['DONE01'] = {'turn_live': True, 'quiet_since': None,
                                        'pause': dict(ended), 'lifecycle': None}
        self.room_programs['UNKN01'] = {'turn_live': True, 'quiet_since': None,
                                        'pause': dict(unknown), 'lifecycle': None}
        code, after = self.request()
        self.assertEqual((code, after['pauses']), (200, {}))
        self.assertEqual((self.card_entry(after, 'DONE01')['group'], self.card_entry(after, 'DONE01')['reason']),
                         (self.card_entry(before, 'DONE01')['group'], self.card_entry(before, 'DONE01')['reason']))

    def test_u03_cards_use_room_pauses_without_a_second_private_reader(self):
        self.seed('LOCA01', starred=False)
        self.seed('STAR01')
        self.evidence.publish('opencode', [{'program': 'UNIV01', 'live': False,
                                            'last_at': (time.time() - 700) * 1000}])
        asked = []

        def read(cores):
            asked.append(set(cores))
            return {}
        self.httpd.pause_reader = read
        pause = self.paused()
        # SCAN01 has no card, star or evidence row: the canonical program answer alone names it, and the deleted
        # scan-based core discovery is not a second pause source.
        self.room_programs.update({core: {'turn_live': False, 'quiet_since': None,
                                          'pause': dict(pause), 'lifecycle': None}
                                  for core in ('LOCA01', 'STAR01', 'UNIV01', 'SCAN01')})
        code, data = self.request()
        self.assertEqual(code, 200, data)
        self.assertEqual(asked, [], 'the canonical Room input must not trigger a second pause reader')
        self.assertEqual(set(data['pauses']), {'LOCA01', 'STAR01', 'UNIV01', 'SCAN01'})

    def test_u03_clear_forgettable_never_clears_a_paused_program(self):
        self.seed('PAUS01')
        self.seed('DONE01')
        pause = self.paused()
        self.room_programs['PAUS01'] = {'turn_live': False, 'quiet_since': None, 'pause': pause, 'lifecycle': None}
        self.httpd.pause_reader = lambda cores: {'PAUS01': pause} if 'PAUS01' in set(cores) else {}
        code, data = self.change('clear', group='forgettable')
        self.assertEqual(code, 200, data)
        self.assertEqual([row['core'] for row in data['cleared']], ['DONE01'])
        self.assertEqual(set(self.pins.all()), {'program:PAUS01'})
        self.assertEqual(self.ledger, {})

    def test_u03_cards_read_as_before_without_a_pause_reader(self):
        self.seed('CARD01')
        code, plain = self.request()
        self.assertEqual((code, plain['pauses']), (200, {}))
        self.assertEqual(self.request('/api/program-cards?core=CARD01')[1]['pauses'], {})
        # The published cards answer owns its pauses: a leftover custom pause reader is not on this route at all.
        self.httpd.pause_reader = lambda cores: (_ for _ in ()).throw(RuntimeError('Program Core is down'))
        code, answer = self.request()
        self.assertEqual(code, 200, answer)
        self.assertEqual(answer['pauses'], {})
        self.assertEqual([[p['core'] for p in g['programs']] for g in answer['groups']],
                         [[p['core'] for p in g['programs']] for g in plain['groups']])

    def test_a_resident_done_process_is_never_a_live_program(self):
        self.seed('CARD01', result='running')
        now = time.time()
        # Room.programs says the turn is closed while the process is kept: kept, not working.
        self.room_programs = {'CARD01': {'turn_live': False, 'quiet_since': now - 3600,
                                          'pause': None, 'lifecycle': None}}
        self.builder.refresh(wait=True)
        data = self.single('CARD01')
        self.assertIs(data['program']['live'], False)
        self.assertEqual(data['program']['group'], 'needs_you')
        # A projected live turn wins over the old evidence row in the other direction too.
        self.room_programs = {'CARD01': {'turn_live': True, 'quiet_since': None,
                                          'pause': None, 'lifecycle': None}}
        self.builder.refresh(wait=True)
        data = self.single('CARD01')
        self.assertIs(data['program']['live'], True)
        self.assertEqual(data['program']['group'], 'running')
        # Unknown stays unknown: no Room answer is no verdict, never the evidence row's old live bool.
        self.room_programs = {}
        self.evidence.publish('claude', [{'program': 'CARD01', 'live': True, 'last_at': int(now * 1000)}])
        self.builder.refresh(wait=True)
        data = self.single('CARD01')
        self.assertIsNone(data['program']['live'])


if __name__ == '__main__':
    unittest.main()
