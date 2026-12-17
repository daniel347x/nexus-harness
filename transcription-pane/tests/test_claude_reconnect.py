"""App Reconnect and Manager control (claude_live.ClaudeFacade): the locked U2-P5 resume and host controls.

Every double is test-named and injected: Room's session row, the host's runtime answer, the resume
act and the control transport. Nothing opens the engine store, the host or a live file.
"""
from __future__ import annotations

import threading
import unittest
import unittest.mock
import uuid
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'scripts'))
sys.path.insert(0, str(REPO / 'transcription-pane'))

import claude_live  # noqa: E402

SESSION = 'cc-11111111-1111-4111-8111-111111111111'
DOOR = 'paired:credential-1'


class Rooms:
    """Room.session's own answer, scripted per test; every read is recorded."""

    def __init__(self, **rows):
        self.rows = rows
        self.reads = []

    def __call__(self, sid):
        self.reads.append(sid)
        row = self.rows.get(sid)
        if row is None:
            return {'ok': False, 'code': 'not_found', 'message': 'no row'}
        return {'ok': True, 'data': dict(row)}


def row(**overrides):
    base = {'id': SESSION, 'engine': 'claude', 'generation': 3, 'role': 'Manager',
            'process': 'gone', 'close_requested_at': None, 'transcript_path': '/tmp/t.jsonl',
            'cwd': '/work', 'started_at': 100.0, 'label': 'Manager-Session-9',
            'native_uuid': SESSION[3:]}
    base.update(overrides)
    return base


class Host:
    def __init__(self, state=None):
        self.state = state if state is not None else {'execution_id': SESSION, 'state': 'exited',
                                                      'owner': 'gone', 'generation': 3}
        self.calls = []

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == 'state':
            return dict(self.state)
        if method == 'begin_control':
            return {'request_id': params['request_id'], 'operation': params['operation'],
                    'generation': params['generation'], 'accepted': True}
        raise AssertionError((method, params))

    def controls(self):
        return [call for call in self.calls if call[0] == 'begin_control']


class Resume:
    """U2-P5's resume double: records its exact arguments and commits the new generation."""

    def __init__(self, rooms, generation=4):
        self.rooms = rooms
        self.generation = generation
        self.calls = []

    def __call__(self, session, **kwargs):
        self.calls.append((session, kwargs))
        self.rooms.rows[session]['generation'] = self.generation
        return {'session': session, 'generation': self.generation}


class HistoryStub:
    lock = threading.RLock()


def facade(rooms, host=None, resume=None):
    return claude_live.ClaudeFacade(HistoryStub(), host_client=host or Host(),
                                    command_client=host or Host(), room=rooms,
                                    open_managers=lambda: [], resume=resume)


class ReconnectTests(unittest.TestCase):
    def test_a_gone_manager_reconnects_through_the_one_admitted_resume_act(self):
        rooms = Rooms(**{SESSION: row()})
        resume = Resume(rooms)
        subject = facade(rooms, resume=resume)
        authority = subject.target_authority(executionId=SESSION)
        reply = subject.reconnect(authority['targetRef'], SESSION, 3, door=DOOR)
        self.assertEqual(resume.calls, [(SESSION, {'expect_generation': 3, 'live_replacement': False,
                                                   'attested_actor': True, 'door': DOOR})])
        self.assertEqual(reply['previousGeneration'], 3)
        self.assertEqual(reply['generation'], 4)
        self.assertEqual(reply['lifecycle'], 'sleeping')
        for forbidden in ('cwd', 'effort', 'system_prompt', 'model'):
            self.assertNotIn(forbidden, resume.calls[0][1])

    def test_an_alive_manager_is_not_reconnected(self):
        rooms = Rooms(**{SESSION: row(process='alive')})
        resume = Resume(rooms)
        subject = facade(rooms, resume=resume)
        authority = subject.target_authority(executionId=SESSION)
        with self.assertRaises(claude_live.ReaderError) as caught:
            subject.reconnect(authority['targetRef'], SESSION, 3, door=DOOR)
        self.assertEqual((caught.exception.code, caught.exception.status), (409, 'refused'))
        self.assertEqual(resume.calls, [])

    def test_a_closed_manager_is_not_reconnected(self):
        rooms = Rooms(**{SESSION: row(close_requested_at=9.0)})
        resume = Resume(rooms)
        subject = facade(rooms, resume=resume)
        authority = subject.target_authority(executionId=SESSION)
        with self.assertRaises(claude_live.ReaderError) as caught:
            subject.reconnect(authority['targetRef'], SESSION, 3, door=DOOR)
        self.assertIn('closed', str(caught.exception))
        self.assertEqual(resume.calls, [])

    def test_an_unknown_process_is_not_reconnected(self):
        rooms = Rooms(**{SESSION: row(process='not known')})
        subject = facade(rooms, resume=Resume(rooms))
        authority = subject.target_authority(executionId=SESSION)
        with self.assertRaises(claude_live.ReaderError) as caught:
            subject.reconnect(authority['targetRef'], SESSION, 3, door=DOOR)
        self.assertIn('not known to be gone', str(caught.exception))

    def test_a_stale_expected_generation_refuses_before_the_act(self):
        rooms = Rooms(**{SESSION: row(generation=5)})
        resume = Resume(rooms)
        subject = facade(rooms, resume=resume)
        authority = subject.target_authority(executionId=SESSION)
        with self.assertRaises(claude_live.ReaderError) as caught:
            subject.reconnect(authority['targetRef'], SESSION, 3, door=DOOR)
        self.assertEqual(caught.exception.status, 'stale-generation')
        self.assertEqual(resume.calls, [])

    def test_other_engines_and_roles_never_offer_reconnect(self):
        for overrides in ({'engine': 'opencode'}, {'role': 'Conductor'}):
            self.assertTrue(claude_live.ClaudeFacade._reconnect_blockers(row(**overrides)), overrides)

    def test_the_default_resume_is_the_admitted_oc_seat_producer(self):
        rooms = Rooms(**{SESSION: row()})
        subject = facade(rooms)
        authority = subject.target_authority(executionId=SESSION)
        import oc_seat
        calls = []

        def resume(session, **kwargs):
            calls.append((session, kwargs))
            rooms.rows[session]['generation'] = 4
            return {'session': session, 'generation': 4}

        with unittest.mock.patch.object(oc_seat, 'resume_session', resume):
            reply = subject.reconnect(authority['targetRef'], SESSION, 3, door=DOOR)
        self.assertEqual(calls, [(SESSION, {'expect_generation': 3, 'live_replacement': False,
                                            'attested_actor': True, 'door': DOOR})])
        self.assertEqual((reply['previousGeneration'], reply['generation'], reply['lifecycle']),
                         (3, 4, 'sleeping'))


class ControlTests(unittest.TestCase):
    def target(self, host=None, rows=None):
        rooms = rows if rows is not None else Rooms(**{SESSION: row(process='alive')})
        host = host or Host()
        subject = facade(rooms, host=host)
        authority = subject.target_authority(executionId=SESSION)
        return subject, host, rooms, authority['targetRef']

    def test_interrupt_uses_the_press_generation_and_its_request_id(self):
        subject, host, rooms, ref = self.target()
        rid = str(uuid.uuid4())
        result = subject.manager_operation('interrupt', ref, SESSION, 3,
                                           door=DOOR, requestId=rid, reason='stop')
        self.assertEqual(result['controlReceipt']['operation'], 'interrupt')
        params = host.controls()[0][1]
        self.assertEqual(params['generation'], 3)
        self.assertEqual(params['request_id'], rid)
        self.assertTrue(params['cancel_queued'])

    def test_apply_effort_uses_the_press_generation(self):
        subject, host, rooms, ref = self.target()
        rid = str(uuid.uuid4())
        subject.manager_operation('apply_effort', ref, SESSION, 3, door=DOOR, requestId=rid, effort='xhigh')
        params = host.controls()[0][1]
        self.assertEqual((params['operation'], params['effort'], params['generation']),
                         ('apply_effort', 'xhigh', 3))

    def test_a_stale_generation_refuses_before_any_host_control(self):
        rooms = Rooms(**{SESSION: row(process='alive')})
        subject, host, rooms, ref = self.target(rows=rooms)
        rooms.rows[SESSION]['generation'] = 5  # the host's own act moved on after the press
        with self.assertRaises(claude_live.ReaderError) as caught:
            subject.manager_operation('interrupt', ref, SESSION, 3, door=DOOR,
                                      requestId=str(uuid.uuid4()))
        self.assertEqual(caught.exception.status, 'generation')
        self.assertEqual(host.controls(), [])

    def test_resume_model_is_the_admitted_resume_with_the_model_and_door(self):
        rooms = Rooms(**{SESSION: row(process='alive')})
        resume = Resume(rooms)
        subject = facade(rooms, resume=resume)
        ref = subject.target_authority(executionId=SESSION)['targetRef']
        result = subject.manager_operation('resume_model', ref, SESSION, 3, door=DOOR,
                                           model='anthropic/claude-opus-4-5')
        self.assertEqual(resume.calls, [(SESSION, {'model': 'anthropic/claude-opus-4-5',
                                                   'expect_generation': 3, 'live_replacement': False,
                                                   'attested_actor': True, 'door': DOOR})])
        self.assertEqual(result['status'], 'resumed')
        self.assertEqual(result['generation'], 4)

    def test_an_unknown_action_is_a_schema_refusal(self):
        subject, host, rooms, ref = self.target()
        with self.assertRaises(claude_live.ReaderError) as caught:
            subject.manager_operation('send', ref, SESSION, 3, door=DOOR)
        self.assertEqual(caught.exception.code, 400)
        self.assertEqual(host.controls(), [])


if __name__ == '__main__':
    unittest.main()
