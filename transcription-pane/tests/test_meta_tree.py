"""MA (spec [ap:VXED27] §25 MA, §5 M13): the App asks Meta. ClaudeFacade._lineage and opencode_programs.opencode_row take
Meta's answer for a session's program, Conductor number and parent (oc_meta.places: one batch read of Meta's index a
read, wired by server.main), and keep the stamp's own reading, its parent by Meta's own rule, where Meta holds none;
and the read-only route /api/program-shape answers Meta's program(p, shape=True).shape for the Running card."""
import scratch_settings  # noqa: F401
import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import program_shape
import server
from claude_live import ClaudeFacade
from claude_reader import ClaudeReader
from opencode_programs import OpenCodePrograms, opencode_row
from test_claude_lockout_batch_a import FleetHost, host_record
from test_pane_program_tree import COND, CORE, LEAD, NOW, FakeOpenCode, oc_session, record

import oc_meta
from test_engine_meta import C1, P, QUICK_NOTE, T0, card, meta_indexed, socket_name

FORK = 'cc-0c1d2e3f-4a5b-4c6d-8e7f-001122334455'
W1 = 'cc-33333333-0000-0000-0000-000000000003'


class MetaAnswers(unittest.TestCase):
    """Meta's answer replaces the stamp's for the three facts the tree nests by; without one, the stamp's own."""

    def test_the_claude_lineage_takes_metas_program_number_and_parent(self):
        early = record('worker', {'kind': 'seat', 'quick': True, 'title': f'[ap:{CORE}] ▸ ⚡ quick worker · t'})
        own = ClaudeFacade._lineage(early)
        self.assertNotIn('conductorN', own)
        self.assertNotIn('parent', own)                                # an older start: none stamped, none guessed
        placed = ClaudeFacade._lineage(early, {'program': f'[ap:{CORE}]', 'conductor_n': 1, 'parent': COND})
        self.assertEqual((placed['program'], placed['conductorN'], placed['parent']), (CORE, 1, COND))
        stamped = record('worker', {'kind': 'seat', 'conductor_id': COND, 'title': f'[ap:{CORE}]-001 ▸ seat · t'})
        moved = ClaudeFacade._lineage(stamped, {'program': '[ap:OTHER1]', 'conductor_n': 3, 'parent': LEAD})
        self.assertEqual((moved['program'], moved['conductorN'], moved['parent']), ('OTHER1', 3, LEAD))
        self.assertNotIn('numberSource', moved)                        # Meta answered: no title reading beside it

    def test_the_claude_lineage_takes_metas_facts_field_by_field_and_the_labels_where_meta_has_none(self):
        """The review's P1 ([ap:615J4P]; ruling [ap:H0ZWT9] 3): a session Meta indexes but cannot place never leaves
        the Programs tree; each of the three facts Meta leaves empty is the labels' reading."""
        stamped = record('worker', {'kind': 'seat', 'conductor_id': COND, 'title': f'[ap:{CORE}]-001 ▸ seat · t'})
        own = ClaudeFacade._lineage(stamped)
        empty = ClaudeFacade._lineage(stamped, {'program': None, 'conductor_n': None, 'parent': None})
        self.assertEqual(empty, own)                                   # indexed, not placed: its labels' place, whole
        self.assertEqual((empty['program'], empty['conductorN'], empty['numberSource'], empty['parent']),
                         (CORE, 1, 'title', COND))
        numbered = ClaudeFacade._lineage(stamped, {'program': None, 'conductor_n': 4, 'parent': None})
        self.assertEqual((numbered['program'], numbered['conductorN'], numbered['parent']), (CORE, 4, COND))
        self.assertNotIn('numberSource', numbered)                     # Meta's number: no title reading beside it
        parented = ClaudeFacade._lineage(stamped, {'program': f'[ap:{CORE}]', 'conductor_n': None, 'parent': LEAD})
        self.assertEqual((parented['conductorN'], parented['numberSource'], parented['parent']), (1, 'title', LEAD))
        labelled = record('worker', {'kind': 'seat', 'program_core': CORE, 'conductor_n': 2}, program='')
        self.assertEqual(ClaudeFacade._lineage(labelled, {'program': None, 'conductor_n': None, 'parent': None})['program'],
                         CORE)                                         # the labels' program_core when the record has none
        freestanding = record('helper', {'kind': 'helper', 'quick': True}, program='', parent=LEAD)
        alone = ClaudeFacade._lineage(freestanding, {'program': None, 'conductor_n': None, 'parent': None})
        self.assertEqual((alone.get('program'), alone['parent']), (None, LEAD))   # still in the freestanding forest
        claimed = ClaudeFacade._lineage(freestanding, {'program': f'[ap:{CORE}]', 'conductor_n': None, 'parent': None})
        self.assertEqual(claimed['program'], CORE)                     # Meta's program where it has one
        malformed = ClaudeFacade._lineage(stamped, {'program': 'PROG01', 'conductor_n': 0, 'parent': 'cc-short'})
        self.assertEqual((malformed['program'], malformed['conductorN'], malformed['parent']), (CORE, 1, COND))

    def test_the_claude_lineage_without_meta_reads_its_parent_by_metas_rule(self):
        helper = ClaudeFacade._lineage(record('helper', {'kind': 'helper', 'conductor_id': COND}, parent=LEAD))
        self.assertEqual(helper['parent'], LEAD)                       # the seat that started it, before its Conductor
        seat = ClaudeFacade._lineage(record('worker', {'kind': 'seat', 'conductor_id': COND, 'conductor_n': 1}))
        self.assertEqual(seat['parent'], COND)                         # else the Conductor its start named
        conductor = ClaudeFacade._lineage(record('conductor', {'kind': 'conductor', 'registry_n': 1, 'launched_by': FORK}))
        self.assertEqual(conductor['parent'], FORK)                    # a Conductor: the session that launched it
        self.assertNotIn('parent', ClaudeFacade._lineage(record('worker', {'kind': 'seat', 'conductor_id': 'cc-short'})))

    def test_an_opencode_row_takes_metas_answer_and_without_one_reads_its_parent_by_metas_rule(self):
        helper = oc_session('ses_helper00001', f'[ap:{CORE}]-001 ▸ ⚡ quick helper · x',
                            {'kind': 'helper', 'quick': True, 'program': f'[ap:{CORE}]', 'parent_seat': LEAD,
                             'conductor_sid': COND, 'conductor_n': 1})
        child = oc_session('ses_child000001', 'Build batch (@quick subagent)', parent='ses_helper00001')
        by_id = {helper['id']: helper, child['id']: child}
        own = opencode_row(helper, by_id)
        self.assertEqual((own['program'], own['conductorN'], own['parent']), (CORE, 1, LEAD))
        self.assertEqual(opencode_row(child, by_id)['parent'], 'ses_helper00001')   # a plain child: its native parent
        placed = opencode_row(helper, by_id, {'program': '[ap:OTHER1]', 'conductor_n': 2, 'parent': COND})
        self.assertEqual((placed['program'], placed['conductorN'], placed['parent']), ('OTHER1', 2, COND))
        self.assertEqual((placed['parentSeat'], placed['conductorId']), (LEAD, COND))   # display facts stay its own

    def test_an_opencode_row_takes_metas_facts_field_by_field_and_the_stamps_where_meta_has_none(self):
        """The review's P1 ([ap:615J4P]; ruling [ap:H0ZWT9] 3): a session Meta indexes but cannot place keeps its
        stamp's program, number and parent, never dropping into the freestanding forest."""
        helper = oc_session('ses_helper00001', f'[ap:{CORE}]-001 ▸ ⚡ quick helper · x',
                            {'kind': 'helper', 'quick': True, 'program': f'[ap:{CORE}]', 'parent_seat': LEAD,
                             'conductor_sid': COND, 'conductor_n': 1})
        by_id = {helper['id']: helper}
        own = opencode_row(helper, by_id)
        empty = opencode_row(helper, by_id, {'program': None, 'conductor_n': None, 'parent': None})
        self.assertEqual(empty, own)                                   # indexed, not placed: its stamp's row, whole
        self.assertEqual((empty['program'], empty['conductorN'], empty['parent']), (CORE, 1, LEAD))
        mixed = opencode_row(helper, by_id, {'program': None, 'conductor_n': 2, 'parent': None})
        self.assertEqual((mixed['program'], mixed['conductorN'], mixed['parent']), (CORE, 2, LEAD))
        moved = opencode_row(helper, by_id, {'program': '[ap:OTHER1]', 'conductor_n': None, 'parent': COND})
        self.assertEqual((moved['program'], moved['conductorN'], moved['parent']), ('OTHER1', 1, COND))
        titled = oc_session('ses_seat0000003', f'[ap:{CORE}]-003 ▸ worker · recheck', {'kind': 'seat'})
        kept = opencode_row(titled, {titled['id']: titled}, {'program': None, 'conductor_n': None, 'parent': None})
        self.assertEqual((kept['program'], kept['conductorN'], kept['numberSource']), (CORE, 3, 'title'))
        answered = opencode_row(titled, {titled['id']: titled}, {'program': None, 'conductor_n': 5, 'parent': None})
        self.assertEqual(answered['conductorN'], 5)
        self.assertNotIn('numberSource', answered)                     # Meta's number: no title reading beside it
        malformed = opencode_row(helper, by_id, {'program': 'OTHER1', 'conductor_n': 1000, 'parent': 'ses_x'})
        self.assertEqual((malformed['program'], malformed['conductorN'], malformed['parent']), (CORE, 1, LEAD))


class BatchAsk(unittest.TestCase):
    """One batch ask of Meta per inventory read, with every id read; Meta unreadable is the stamp's reading."""

    def test_the_opencode_reader_asks_meta_once_a_read_for_every_session(self):
        asked = []

        def places(ids):
            asked.append(sorted(ids))
            return {'ses_seat0000001': {'program': f'[ap:{CORE}]', 'conductor_n': 4, 'parent': COND}}
        sessions = [oc_session('ses_seat0000001', f'[ap:{CORE}]-001 ▸ worker · recheck',
                               {'kind': 'seat', 'program': f'[ap:{CORE}]', 'conductor_n': 1}),
                    oc_session('ses_newcond0001', '[ap:NEWPRG]-001 · x',
                               {'kind': 'conductor', 'program': '[ap:NEWPRG]', 'conductor_n': 1})]
        reader = OpenCodePrograms(request=FakeOpenCode(sessions), clock=lambda: NOW, spawn=lambda work: work(),
                                  places=places)
        rows = {r['id']: r for r in reader.programs()['sessions']}
        self.assertEqual(asked, [['ses_newcond0001', 'ses_seat0000001']])
        self.assertEqual((rows['ses_seat0000001']['conductorN'], rows['ses_seat0000001']['parent']), (4, COND))
        self.assertEqual(rows['ses_newcond0001']['conductorN'], 1)     # Meta holds none: its stamp's
        down = OpenCodePrograms(request=FakeOpenCode(sessions), clock=lambda: NOW, spawn=lambda work: work(),
                                places=lambda ids: 1 / 0)
        self.assertEqual({r['id']: r['conductorN'] for r in down.programs()['sessions']},
                         {'ses_seat0000001': 1, 'ses_newcond0001': 1})  # Meta unreadable: still served, stamps

    def test_the_claude_follower_batches_meta_for_manager_and_week_builds(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        seat = host_record('bbbbbbbb-2222-4222-8222-222222222222', role='worker', cwd='/fixture/quick-worker')
        seat.update(program=f'[ap:{CORE}]', labels={'kind': 'seat', 'quick': True, 'manager_session': '184'})
        manager = host_record('aaaaaaaa-1111-4111-8111-111111111111', cwd='/fixture/manager-sessions')
        asked = []

        def places(ids):
            asked.append(sorted(ids))
            return {seat['execution_id']: {'program': f'[ap:{CORE}]', 'conductor_n': 1, 'parent': COND}}
        facade = ClaudeFacade(ClaudeReader([{'id': 'fixture', 'root': temp.name}]), FleetHost([manager, seat]),
                              places=places)
        self.addCleanup(facade.claude_list.close)
        rows = {r['uuid'][:8]: r for r in facade.sessions()['sessions']}
        self.assertEqual(asked, [[manager['execution_id']], [seat['execution_id']]])
        self.assertEqual(rows['bbbbbbbb']['lineage'], {'program': CORE, 'kind': 'seat', 'conductorN': 1, 'parent': COND,
                                                        'quick': True, 'managerSession': '184'})
        asked.clear()
        facade.sessions(storeRef=facade.store_ref)
        self.assertEqual(asked, [], 'a full request does not ask Meta')


class RealMeta(unittest.TestCase):
    def test_both_adapters_take_the_real_metas_answers_through_oc_meta_places(self):
        """The reader contract's seam (engine.meta): the real Meta on in-memory adapters (meta_indexed), asked once
        through oc_meta.places; an id its index lacks is absent, so its row keeps its stamp."""
        meta = meta_indexed(roots={P: {'name': f'{P} Demo #prog', 'note': QUICK_NOTE,
                                       'registry': [{'number': 1, 'execution': {'backend': 'claude', 'id': C1}}]}},
                            claude=[card(C1, title=f'{P}-001 · Demo', role='conductor'),
                                    card(W1, socket='[ap:SOCK01]', labels={'conductor_id': C1})],
                            opencode=[{'id': 'ses_seat0000009', 'title': 'seat',
                                       'time': {'created': T0 * 1000, 'updated': T0 * 1000},
                                       'metadata': {'program': P, 'kind': 'seat', 'conductor_sid': C1}}])
        places = oc_meta.places([C1, W1, 'ses_seat0000009', 'ses_neverseen01'], meta=meta)
        self.assertEqual(places, {C1: {'program': P, 'conductor_n': 1, 'parent': None},
                                  W1: {'program': P, 'conductor_n': 1, 'parent': C1},
                                  'ses_seat0000009': {'program': P, 'conductor_n': 1, 'parent': C1}})
        lineage = ClaudeFacade._lineage({'execution_id': W1, 'role': 'worker', 'program': P,
                                         'labels': {'kind': 'seat', 'conductor_id': C1}}, places[W1])
        self.assertEqual((lineage['program'], lineage['conductorN'], lineage['parent']), ('PROG01', 1, C1))
        seat = oc_session('ses_seat0000009', 'seat', {'program': P, 'kind': 'seat', 'conductor_sid': C1})
        row = opencode_row(seat, {seat['id']: seat}, places['ses_seat0000009'])
        self.assertEqual((row['program'], row['conductorN'], row['parent']), ('PROG01', 1, C1))


class ShapeRoute(unittest.TestCase):
    def setUp(self):
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()

    def request(self, route, method='GET', headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        connection.request(method, route, headers=headers or {})
        response = connection.getresponse()
        reply = json.loads(response.read())
        connection.close()
        return response.status, reply

    def test_the_route_answers_metas_shape_get_only_same_origin_and_bounded(self):
        meta = meta_indexed(roots={P: {'name': f'{P} Demo #prog', 'note': QUICK_NOTE, 'registry': [
            {'number': 1, 'execution': {'backend': 'claude', 'id': C1}}],
            'children': [{'id': 'sock1', 'name': socket_name('SOCK01', 'build', 1), 'created': T0}]}},
            claude=[card(C1, title=f'{P}-001 · Demo', role='conductor', busy=True)])
        asked = []
        self.httpd.program_shape = lambda core: asked.append(core) or program_shape.read(core, meta=meta)
        status, reply = self.request('/api/program-shape?program=PROG01')
        self.assertEqual((status, reply['program'], reply['shape_version'], asked), (200, P, 1, ['PROG01']))
        self.assertEqual(reply, meta.program(P, shape=True).shape | {'as_of': reply['as_of']})
        self.httpd.program_shape = lambda core: program_shape.read(core, meta=meta, limit=64)
        self.assertEqual(self.request('/api/program-shape?program=PROG01')[0], 413)     # too large: refused, not cropped
        self.httpd.program_shape = lambda core: program_shape.read(core, meta=meta)
        self.assertEqual(self.request('/api/program-shape?program=NOSUCH')[0], 404)
        self.httpd.program_shape = lambda core: 1 / 0
        status, reply = self.request('/api/program-shape?program=PROG01')
        self.assertEqual((status, reply['status']), (503, 'unavailable'))
        for route, method, headers, code in (
                ('/api/program-shape', 'GET', {}, 400),
                ('/api/program-shape?program=prog01', 'GET', {}, 400),
                ('/api/program-shape?program=../x', 'GET', {}, 400),
                ('/api/program-shape?program=PROG01&program=PROG02', 'GET', {}, 400),
                ('/api/program-shape?program=PROG01&x=1', 'GET', {}, 400),
                ('/api/program-shape?program=PROG01', 'POST', {}, 405),
                ('/api/program-shape?program=PROG01', 'GET', {'Origin': 'http://evil.example'}, 403),
                ('/api/program-shape?program=PROG01', 'OPTIONS', {}, 403)):
            self.assertEqual(self.request(route, method, headers)[0], code, (route, method, headers))


if __name__ == '__main__':
    unittest.main()
