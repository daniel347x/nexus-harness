"""Neon (Antigravity) Manager App bridge, identity, read/Refine, Send and reconnect tests.

Uses one inert Host fixture shaped identically to the Antigravity Runtime checkpoint
(commit 7731899b) wired into real claude_launch, ClaudeFacade, ClaudeList and server.py
HTTP routes on an ephemeral 127.0.0.1:0 port. No live native process, Workflowy or
production socket is touched.
"""
import scratch_settings
import copy
import hashlib
import http.client
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import uuid as uuidlib
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))

import claude_launch
import model_catalog
import claude_live
import item_keys
import marks
import round_reads
import server
import session_card
from claude_headless import card_writer
from claude_headless.errors import SEND_BUSY, error_object
from claude_live import ClaudeFacade
from claude_reader import ClaudeReader, ReaderError
from engine.mark.store import MarkStore
from engine.prog.store import ProgRecords
from engine.store import Store

AGY_UUID = '11111111-2222-4333-8444-555555555555'
AGY_EXEC = 'agy-' + AGY_UUID
CC_UUID = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
CC_EXEC = 'cc-' + CC_UUID
LAUNCH_UUID = '22222222-3333-4444-8555-666666666666'
LAUNCH_EXEC = 'agy-' + LAUNCH_UUID
NATIVE_SID = '99999999-8888-4777-8666-555555555555'
STORE_ID = 'store-agy-fixture'


def make_agy_record(host_uuid=AGY_UUID, *, generation=1, state='ready', owner='owned',
                    busy=False, manager_session='401', native_session_id=NATIVE_SID,
                    started_at=1700000000.0, occupancy=42000, window=1048576):
    eid = 'agy-' + host_uuid
    is_ready = state == 'ready' and owner == 'owned'
    return {
        'backend': 'antigravity',
        'execution_id': eid,
        'host_uuid': host_uuid,
        'generation': generation,
        'role': 'Manager',
        'agent': 'manager-neon-xhigh',
        'model': 'gemini-4-neon',
        'effort': 'xhigh',
        'state': state,
        'owner': owner,
        'durability': 'verified',
        'setup_complete': is_ready,
        'ready': is_ready,
        'phase': 'running' if busy else ('idle' if is_ready else 'ended'),
        'choices': {'verified': True, 'model': 'gemini-4-neon', 'effort': 'xhigh'},
        'busy': busy,
        'native_session_id': native_session_id,
        'workspace': '/fixture/agy-workspace',
        'labels': {'manager_session': manager_session, 'result_required': 'false'},
        'program': None,
        'socket': None,
        'parent': None,
        'pending_inputs': [],
        'last_input_uuid': None,
        'first_launched_at': started_at,
        'started_at': started_at,
        'last_activity_at': started_at + 12.0,
        'context': {
            'ok': True,
            'occupancy': occupancy,
            'reported_window': window,
            'source_timestamp': '2026-12-06T03:00:00Z',
            'arrival_at': started_at + 10.0,
            'planning_reference': {'tokens': 498303, 'model': 'gemini-4-neon-xhigh'},
            'advisory': {'target_tokens': 448472, 'fraction_used': round(occupancy / 498303, 4)},
        },
    }


def make_agy_card1(record, *, version=1, store_id=STORE_ID):
    owner = record.get('owner')
    state = record.get('state')
    busy = bool(record.get('busy'))
    pending = list(record.get('pending_inputs') or ())
    is_ready = state == 'ready' and owner == 'owned' and record.get('durability', 'verified') == 'verified'
    proc_state = 'starting' if state == 'initializing' else ('alive' if owner == 'owned' else 'absent')
    turn_state = 'in_progress' if busy else 'idle'
    if busy or pending:
        episode = {'state': 'open', 'input': record.get('last_input_uuid') or (pending[0] if pending else None), 'outcome': None}
    elif record.get('last_input_uuid'):
        episode = {'state': 'closed', 'input': record.get('last_input_uuid'), 'outcome': 'succeeded'}
    else:
        episode = {'state': 'closed' if is_ready else 'none', 'input': None, 'outcome': 'succeeded' if is_ready else None}
    return session_card.card(
        id=record['execution_id'],
        runtime='neon',
        native_id=record.get('native_session_id'),
        generation=record.get('generation'),
        lifetime_class='manager' if (record.get('role') or '').lower() == 'manager' else 'job',
        identity={'role': record.get('role'), 'program': record.get('program'),
                  'socket': record.get('socket'), 'parent': record.get('parent'),
                  'agent': record.get('agent')},
        labels=copy.deepcopy(record.get('labels') or {}),
        process={'state': proc_state, 'ready': is_ready},
        turn={'state': turn_state},
        episode=episode,
        work={'coverage': 'complete', 'tasks': [], 'running': 0, 'wake': 'none',
              'pending_inputs': len(pending), 'retry': False, 'recovery': False,
              'native_idle': not busy, 'advisories': []},
        version=version,
        store={'kind': 'host_neon', 'id': store_id},
    )


def make_agy_card(record, *, version=1, store_id=STORE_ID):
    is_ready = record.get('state') == 'ready' and record.get('owner') == 'owned' and record.get('durability') == 'verified'
    return {
        'backend': 'antigravity',
        'execution_id': record['execution_id'],
        'host_uuid': record['host_uuid'],
        'generation': record['generation'],
        'role': record['role'],
        'agent': record['agent'],
        'model': record['model'],
        'effort': record['effort'],
        'state': record['state'],
        'owner': record['owner'],
        'durability': record.get('durability', 'verified'),
        'ready': is_ready,
        'phase': 'running' if record.get('busy') else ('idle' if is_ready else 'ended'),
        'busy': bool(record.get('busy')),
        'native_session_id': record.get('native_session_id'),
        'workspace': record.get('workspace'),
        'labels': copy.deepcopy(record.get('labels') or {}),
        'program': record.get('program'),
        'socket': record.get('socket'),
        'parent': record.get('parent'),
        'first_launched_at': record.get('first_launched_at'),
        'last_activity_at': record.get('last_activity_at'),
        'context': copy.deepcopy(record.get('context')),
        'version': version,
        'card_version': version,
        'card1': make_agy_card1(record, version=version, store_id=store_id),
    }


def make_cc_record(native_uuid=CC_UUID, *, started_at=1700000100.0):
    return {
        'execution_id': 'cc-' + native_uuid,
        'native_uuid': native_uuid,
        'generation': 1,
        'role': 'Manager',
        'state': 'ready',
        'owner': 'host',
        'initialized': True,
        'cwd': '/fixture/cc',
        'started_at': started_at,
        'first_launched_at': started_at,
        'last_activity_at': started_at + 5.0,
        'pending_message_uuids': [],
        'labels': {'manager_session': '400'},
    }


def make_agy_rows(host_uuid=AGY_UUID):
    sid = uuidlib.UUID(host_uuid)
    def row_uuid(step):
        return str(uuidlib.uuid5(sid, json.dumps([NATIVE_SID, step])))
    return [
        {
            'seq': 0, 'uuid': row_uuid(0), 'kind': 'user', 'scope': 'main', 'status': 'ok',
            'text': 'Hello Neon Manager, inspect the queue.',
            'textBytes': 38, 'time': '2026-12-06T03:00:01Z', 'generation': 1,
            'native_session_id': NATIVE_SID, 'step_index': 0,
            'native_type': 'USER_INPUT', 'native_source': 'USER_EXPLICIT',
            'native_status': 'DONE', 'model': None, 'isMeta': False, 'partial': False, 'calls': [],
        },
        {
            'seq': 1, 'uuid': row_uuid(1), 'kind': 'meta', 'scope': 'main', 'status': 'ok',
            'text': 'BEGIN TOOL RESULT DATA\ninternal tool payload must stay metadata',
            'textBytes': 65, 'time': '2026-12-06T03:00:02Z', 'generation': 1,
            'native_session_id': NATIVE_SID, 'step_index': 1,
            'native_type': 'USER_INPUT', 'native_source': 'SYSTEM_INJECTED',
            'native_status': 'DONE', 'model': None, 'isMeta': True, 'partial': False, 'calls': [],
        },
        {
            'seq': 2, 'uuid': row_uuid(2), 'kind': 'meta', 'scope': 'main', 'status': 'ok',
            'text': 'tool observation raw stdout',
            'textBytes': 27, 'time': '2026-12-06T03:00:03Z', 'generation': 1,
            'native_session_id': NATIVE_SID, 'step_index': 2,
            'native_type': 'TOOL_OBSERVATION', 'native_source': 'TOOL',
            'native_status': 'DONE', 'model': None, 'isMeta': True, 'partial': False, 'calls': [],
        },
        {
            'seq': 3, 'uuid': row_uuid(3), 'kind': 'meta', 'scope': 'main', 'status': 'ok',
            'text': 'unknown native event record',
            'textBytes': 27, 'time': '2026-12-06T03:00:04Z', 'generation': 1,
            'native_session_id': NATIVE_SID, 'step_index': 3,
            'native_type': 'FUTURE_NATIVE_TYPE', 'native_source': 'SYSTEM',
            'native_status': 'DONE', 'model': None, 'isMeta': True, 'partial': False, 'calls': [],
        },
        {
            'seq': 4, 'uuid': row_uuid(4), 'kind': 'assistant', 'scope': 'main', 'status': 'ok',
            'text': 'Queue checked: two programs are active and healthy.',
            'textBytes': 51, 'time': '2026-12-06T03:00:05Z', 'generation': 1,
            'native_session_id': NATIVE_SID, 'step_index': 4,
            'native_type': 'PLANNER_RESPONSE', 'native_source': 'MODEL',
            'native_status': 'DONE', 'model': 'gemini-4-neon-xhigh', 'isMeta': False, 'partial': False, 'calls': [],
        },
    ]


class AgyHostFixture:
    """Inert Host stand-in matching commit 7731899b's Claude + Antigravity dispatch schema."""

    def __init__(self, *, agy_records=None, cc_records=None, rows_by_exec=None):
        self.agy = {r['execution_id']: copy.deepcopy(r) for r in (agy_records or [])}
        self.cc = {r['execution_id']: copy.deepcopy(r) for r in (cc_records or [])}
        self.rows = {k: copy.deepcopy(v) for k, v in (rows_by_exec or {}).items()}
        self.receipts = {}  # (execution_id, message_uuid) -> receipt dict
        self.calls = []
        self.agy_version = 1
        self.agy_changes_log = []  # [(version, execution_id)]
        self.cc_version = 1
        self.send_busy_detail = None
        self.store_id = STORE_ID

    def bump_agy(self, eid):
        self.agy_version += 1
        self.agy_changes_log.append((self.agy_version, eid))

    def agy_epoch(self, execution_id):
        """One stable fixture witness epoch; ToolHost may replace it to prove stale handles."""
        return getattr(self, 'epoch', None) or f'agy-rows/1:{self.store_id}:{self.agy[execution_id]["host_uuid"]}'

    def agy_session(self, execution_id, *, include_tool_bodies=False, **_):
        """Project the fixture's already-projected rows into the shared adapter's snapshot shape.

        The adapter itself is proved against real files by ``scripts/test_w6_host_p4.py``; these
        bridge tests exercise the App wire contract and mutate fixture rows between reads, so they
        serve the same row dialect directly through the facade's one adapter seam.
        """
        record = self.agy.get(execution_id)
        if record is None:
            raise FileNotFoundError(execution_id)
        rows = []
        for index, row in enumerate(self.rows.get(execution_id, [])):
            projected = copy.deepcopy(row)
            projected.setdefault('seq', index)
            projected.setdefault('offset', 0)
            projected.setdefault('end', 0)
            projected.setdefault('generation', record.get('generation', 1))
            projected.setdefault('recordSha256', hashlib.sha256(
                f'fixture row {projected.get("step_index")}'.encode()).hexdigest())
            rows.append(projected)
        return {'schema_version': 2, 'execution_id': execution_id, 'host_uuid': record['host_uuid'],
                'generation': record.get('generation', 1), 'epoch': self.agy_epoch(execution_id),
                'rows': rows, 'total': len(rows),
                'witness': {'kind': 'antigravity-native', 'execution': execution_id, 'files': []},
                'sources': [{'native_session_id': record.get('native_session_id'), 'generation': 1,
                             'run_dir': None, 'path': None}]}

    def call(self, method, **params):
        self.calls.append((method, copy.deepcopy(params)))
        if method == 'health':
            return {
                'protocol_version': 1,
                'list_window_days': 14,
                'questions': 1,
                'antigravity_manager': 1,
                'antigravity_events': 1,
                'antigravity_operations': [
                    'launch', 'send', 'state', 'list', 'receipt', 'context',
                    'changes', 'select', 'card', 'events', 'resume', 'load', 'close',
                ],
            }
        if method == 'list':
            return [copy.deepcopy(r) for r in self.cc.values()]
        if method == 'session':
            rec = self.cc.get(params.get('id'))
            if rec is None:
                return {'store': self.store_id, 'version': self.cc_version, 'row': None,
                        'writer': {'tick_age_ms': 10, 'stalled': False}}
            resident = 1 if rec.get('owner') == 'host' else 0
            c1 = card_writer.claude_card(copy.deepcopy(rec), live=(resident, None))
            if c1['process']['state'] == 'alive':
                c1['process']['ready'] = bool(rec.get('initialized')) and c1['process']['ready']
            row = {
                'id': rec['execution_id'], 'native_uuid': rec.get('native_uuid'), 'generation': rec.get('generation'),
                'role': rec.get('role'), 'labels': copy.deepcopy(rec.get('labels') or {}), 'card1': c1,
                'version': self.cc_version, 'record_rowid': self.cc_version, 'session_rowid': self.cc_version,
                'resident': resident, 'settled_at': None, 'writer': {'tick_age_ms': 10, 'stalled': False},
            }
            return {'store': self.store_id, 'version': self.cc_version, 'row': row,
                    'writer': {'tick_age_ms': 10, 'stalled': False}}
        if method == 'changes':
            return {'store': self.store_id, 'version': self.cc_version, 'rows': [], 'has_more': False,
                    'writer': {'tick_age_ms': 10, 'stalled': False}}
        if method == 'select':
            by, value = params.get('by'), params.get('value')
            rows = [copy.deepcopy(r) for r in self.cc.values()
                    if (by == 'role' and r.get('role') == value)
                    or (by == 'execution_id' and r.get('execution_id') == value)]
            return {'store': self.store_id, 'rows': rows}
        if method == 'state':
            return copy.deepcopy(self.cc.get(params['execution_id']))
        if method != 'antigravity':
            raise AssertionError(f'unexpected Host method {method!r}: {params!r}')
        return self._antigravity(**params)

    def _antigravity(self, operation, **params):
        if operation == 'card':
            rec = self.agy.get(params['execution_id'])
            if rec is None:
                return None
            return {'store': self.store_id, 'version': self.agy_version, 'card_version': self.agy_version,
                    'card': make_agy_card(rec, version=self.agy_version, store_id=self.store_id),
                    'writer': {'tick_age_ms': 10, 'stalled': False}}
        if operation == 'select':
            by, value = params['by'], params['value']
            rows = []
            for rec in self.agy.values():
                if by == 'role' and rec.get('role') == value:
                    rows.append(make_agy_card(rec, version=self.agy_version, store_id=self.store_id))
                elif by == 'execution_id' and rec.get('execution_id') == value:
                    rows.append(make_agy_card(rec, version=self.agy_version, store_id=self.store_id))
            return {'store': self.store_id, 'rows': rows}
        if operation == 'changes':
            since = params.get('since', 0)
            if since >= (1 << 60):
                return {'store': self.store_id, 'version': self.agy_version, 'rows': [], 'has_more': False,
                        'writer': {'tick_age_ms': 10, 'stalled': False}}
            changed = []
            seen = set()
            for ver, eid in self.agy_changes_log:
                if ver > since and eid not in seen and eid in self.agy:
                    seen.add(eid)
                    changed.append(make_agy_card(self.agy[eid], version=self.agy_version, store_id=self.store_id))
            return {'store': self.store_id, 'version': self.agy_version, 'rows': changed, 'has_more': False,
                    'writer': {'tick_age_ms': 10, 'stalled': False}}
        if operation == 'state':
            rec = self.agy.get(params['execution_id'])
            return copy.deepcopy(rec) if rec else None
        if operation == 'events':
            eid = params['execution_id']
            rec = self.agy.get(eid)
            if rec is None:
                return None
            offset = params.get('offset', 0)
            limit = params.get('limit', 100)
            all_rows = self.rows.get(eid, [])
            sliced = copy.deepcopy(all_rows[offset:offset + limit])
            total = len(all_rows)
            more = offset + len(sliced) < total
            return {
                'schema_version': 1,
                'store': self.store_id,
                'execution_id': eid,
                'host_uuid': rec['host_uuid'],
                'generation': rec['generation'],
                'epoch': f'agy-rows/1:{self.store_id}:{rec["host_uuid"]}',
                'offset': offset,
                'total': total,
                'has_more': more,
                'next_offset': offset + len(sliced) if more else None,
                'rows': sliced,
            }
        if operation == 'launch':
            host_uuid = params['host_uuid']
            eid = 'agy-' + host_uuid
            if eid in self.agy:
                raise ReaderError(409, 'refused', 'UUID already registered')
            rec = make_agy_record(
                host_uuid,
                state='initializing',
                owner='owned',
                manager_session=(params.get('labels') or {}).get('manager_session', ''),
            )
            rec['model'] = params['model']
            rec['effort'] = params['effort']
            rec['role'] = params['role']
            rec['labels'] = copy.deepcopy(params.get('labels') or {})
            self.agy[eid] = rec
            self.rows.setdefault(eid, [])
            self.bump_agy(eid)
            return copy.deepcopy(rec)
        if operation == 'receipt':
            key = (params['execution_id'], params['message_uuid'])
            rec = self.receipts.get(key)
            return copy.deepcopy(rec) if rec else None
        if operation == 'send':
            eid = params['execution_id']
            mid = params['message_uuid']
            rec = self.agy.get(eid)
            if rec is None:
                raise ReaderError(404, 'missing', 'unknown Antigravity execution')
            prev = self.receipts.get((eid, mid))
            if prev is not None:
                if prev['original'] != params['original'] or prev['submitted'] != params['submitted']:
                    raise ReaderError(409, 'refused', 'same message UUID has different exact input')
                return copy.deepcopy(prev)
            if params.get('only_if_idle') and (rec.get('busy') or self.send_busy_detail):
                detail = self.send_busy_detail or 'Antigravity Manager is busy'
                raise ReaderError(409, 'refused', detail, error=error_object(SEND_BUSY, detail))
            if rec.get('owner') != 'owned':
                raise ReaderError(409, 'exit', 'native owner is unavailable')
            receipt = {
                'backend': 'antigravity',
                'execution_id': eid,
                'generation': params['generation'],
                'message_uuid': mid,
                'original': params['original'],
                'submitted': params['submitted'],
                'accepted': True,
                'durable': True,
                'consumed': False,
                'responded': False,
                'completed': False,
                'status': 'accepted',
                'only_if_idle': bool(params.get('only_if_idle')),
            }
            self.receipts[(eid, mid)] = receipt
            rec['pending_inputs'] = [mid]
            rec['last_input_uuid'] = mid
            return copy.deepcopy(receipt)
        if operation == 'resume':
            eid = params['execution_id']
            rec = self.agy.get(eid)
            if rec is None:
                raise ReaderError(404, 'missing', 'unknown Antigravity execution')
            if rec.get('owner') != 'gone' or not rec.get('native_session_id'):
                raise ReaderError(409, 'refused', 'cannot resume Antigravity execution')
            rec['generation'] += 1
            rec['owner'] = 'owned'
            rec['state'] = 'ready'
            rec['setup_complete'] = True
            rec['ready'] = True
            rec['phase'] = 'idle'
            rec['busy'] = False
            self.bump_agy(eid)
            return copy.deepcopy(rec)
        raise AssertionError(f'unexpected antigravity operation {operation!r}: {params!r}')


class NeonManagerAppTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        # The follower's launch labels and program records read the private engine store; admit this
        # fresh scratch store's mark and program gates once, exactly as the App's other fixtures do.
        store = Store.open()
        try:
            MarkStore(store).admit_fresh()
            ProgRecords.ensure(store)
            ProgRecords(store).mark_migrated()
        finally:
            store.close()
        self.host = AgyHostFixture(
            agy_records=[make_agy_record(AGY_UUID)],
            cc_records=[make_cc_record(CC_UUID)],
            rows_by_exec={AGY_EXEC: make_agy_rows(AGY_UUID)},
        )
        self.now = [1700001000.0]
        self.names = claude_launch.SessionNames(self.root / 'session_names.json')
        self.names.set(AGY_UUID, 'Manager-Session-401', manager_session='401')
        self.names.set(CC_UUID, 'Manager-Session-400', manager_session='400')
        self.first_messages = claude_launch.FirstMessages(self.root / 'first_messages.json')
        self.facade = ClaudeFacade(
            ClaudeReader([{'id': 'fixture', 'root': str(self.root / 'history')}]),
            self.host,
            names=self.names,
            clock=lambda: self.now[0],
        )
        self.facade.claude_list.autostart = False
        # Neon conversation pages now come from the shared on-disk adapter; the fixture serves its
        # in-memory row dialect through that one seam, so wire tests stay independent of real files.
        self._agy_adapter = patch.object(claude_live.agy_transcript, 'read_session',
                                         side_effect=self.host.agy_session)
        self._agy_adapter.start()
        self.follow()

        self.stars_store = server.ItemStars(self.root / 'item_stars', self.root / 'item_stars.lock')
        self.round_reads_store = round_reads.RoundReads(self.root / 'round_reads', self.root / 'round_reads_locks')
        self.marks_store = marks.Registry({
            'item-favorites': marks.ItemFavoritesKind(self.stars_store),
            'round-reads': marks.RoundReadsKind(self.round_reads_store),
        })
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.claude_reader = self.facade
        self.httpd.first_messages = self.first_messages
        self.httpd.item_stars = self.stars_store
        self.httpd.marks = self.marks_store
        self.httpd.launch_rows = server.LaunchRows(self.root / 'launch_rows.sqlite')
        self.httpd.claude_launch_client = self.host
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.facade.claude_list.close()
        self._agy_adapter.stop()
        self.temp.cleanup()

    def follow(self):
        self.now[0] += 11.0
        self.facade.claude_list.request_view('week')
        self.facade.claude_list.follow()

    def req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        hdrs = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body).encode('utf-8')
            hdrs.setdefault('Content-Type', 'application/json')
            hdrs.setdefault('Origin', f'http://127.0.0.1:{self.port}')
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, json.loads(raw.decode('utf-8')) if raw else None

    def open_agy_page(self):
        code, listing = self.req('GET', '/api/claude/sessions?role=Manager&executionId=' + AGY_EXEC)
        self.assertEqual(code, 200, listing)
        row = listing['sessions'][0]
        q = urlencode({'sessionRef': row['sessionRef'], 'scopeRef': row['scopes'][0]['scopeRef']})
        code, page = self.req('GET', '/api/claude/events?' + q)
        self.assertEqual(code, 200, page)
        return row, page

    def test_identity_grammar_item_keys_round_reads_marks(self):
        sk = item_keys.antigravity_session(AGY_UUID)
        self.assertEqual(sk, f'antigravity:{AGY_EXEC}')
        self.assertEqual(item_keys.antigravity_session(AGY_EXEC), sk)
        self.assertIsNotNone(item_keys.SESSION.fullmatch(sk))
        row_uuid = self.host.rows[AGY_EXEC][0]['uuid']
        ik = item_keys.message_key(sk, row_uuid)
        self.assertEqual(ik, f'item:antigravity:{AGY_EXEC}@{row_uuid}')
        self.assertTrue(item_keys.valid(ik))
        self.assertEqual(item_keys.parse(ik), (sk, row_uuid, None))
        self.assertEqual(marks.RoundReadsKind(self.round_reads_store).shard_of(marks.Query({'session': sk})), sk)
        for bad in (f'antigravity:{CC_EXEC}', f'claude:{AGY_EXEC}', 'antigravity:agy-short'):
            self.assertIsNone(item_keys.SESSION.fullmatch(bad))
            with self.assertRaises(marks.MarkError):
                marks.RoundReadsKind(self.round_reads_store).shard_of(marks.Query({'session': bad}))

    def test_launch_defaults_and_neon_launch_stamping(self):
        code, defaults = self.req('GET', '/api/claude/launch-defaults')
        self.assertEqual(code, 200, defaults)
        self.assertEqual(defaults['backend'], 'claude')
        self.assertIn('model', defaults)
        self.assertEqual(defaults['antigravity']['model'], model_catalog.antigravity_launch_descriptor()['launch_default']['model'])
        self.assertEqual(defaults['antigravity']['effort'], model_catalog.antigravity_launch_descriptor()['launch_default']['effort'])
        self.assertIn('gemini-4-neon', defaults['antigravity']['models'])

        compose_stub = lambda *, strict=False, **kw: {
            'text': 'COMPOSED AGY MANAGER PROMPT',
            'doctrine_source': 'fixture:manager-doctrine',
            'drifted': [],
            'warnings': [],
        }
        with patch('claude_headless.manager.compose_agy_manager_prompt', side_effect=compose_stub):
            code, launched = self.req('POST', '/api/claude/launch-manager', {
                'schemaVersion': 1,
                'backend': 'antigravity',
                'nativeUuid': LAUNCH_UUID,
                'name': 'Manager-Session-402',
                'model': 'gemini-4-neon',
                'effort': 'xhigh',
                'managerSession': '402',
            })
        self.assertEqual(code, 200, launched)
        self.assertEqual(launched['backend'], 'antigravity')
        self.assertEqual(launched['executionId'], LAUNCH_EXEC)
        self.assertEqual(launched['uuid'], LAUNCH_UUID)
        self.assertEqual(launched['generation'], 1)
        self.assertEqual(self.names.get(LAUNCH_UUID), 'Manager-Session-402')
        self.assertEqual(self.names.manager_session(LAUNCH_UUID), '402')

        launch_calls = [p for m, p in self.host.calls if m == 'antigravity' and p.get('operation') == 'launch']
        self.assertEqual(len(launch_calls), 1)
        lp = launch_calls[0]
        self.assertEqual(lp['host_uuid'], LAUNCH_UUID)
        self.assertEqual(lp['role'], 'Manager')
        self.assertEqual(lp['model'], 'gemini-4-neon')
        self.assertEqual(lp['effort'], 'xhigh')
        self.assertEqual(lp['labels']['manager_session'], '402')
        self.assertEqual(lp['labels']['result_required'], 'false')

        # Reject prompt/cwd/nativeSessionId from browser
        for bad_field in ({'prompt': 'inject'}, {'cwd': '/tmp'}, {'nativeSessionId': NATIVE_SID}):
            code, err = self.req('POST', '/api/claude/launch-manager', {
                'schemaVersion': 1, 'backend': 'antigravity', 'nativeUuid': str(uuidlib.uuid4()),
                'name': 'Bad', 'model': 'gemini-4-neon', 'effort': 'xhigh', **bad_field,
            })
            self.assertEqual(code, 400, err)

        # Rename supports backend='antigravity'
        code, renamed = self.req('POST', '/api/claude/rename', {
            'schemaVersion': 1, 'backend': 'antigravity', 'uuid': LAUNCH_UUID, 'name': 'Manager-Session-402 Renamed',
        })
        self.assertEqual(code, 200, renamed)
        self.assertEqual(self.names.get(LAUNCH_UUID), 'Manager-Session-402 Renamed')

    def test_single_follower_inventory_and_decoupled_capabilities(self):
        code, listing = self.req('GET', '/api/claude/sessions?role=Manager')
        self.assertEqual(code, 200, listing)
        by_exec = {r['executionId']: r for r in listing['sessions']}
        self.assertIn(CC_EXEC, by_exec)
        self.assertIn(AGY_EXEC, by_exec)

        agy = by_exec[AGY_EXEC]
        self.assertEqual(agy['backend'], 'antigravity')
        self.assertEqual(agy['source'], 'host')
        self.assertEqual(agy['role'], 'Manager')
        self.assertEqual(agy['uuid'], AGY_UUID)
        self.assertEqual(agy['managerSession'], '401')
        self.assertEqual(agy['capabilities']['nativeInput'], True)
        self.assertEqual(agy['capabilities']['controls'], False)
        self.assertEqual(agy['capabilities']['reconnect'], True)
        self.assertEqual(agy['capabilities']['subagents'], False)
        self.assertEqual(agy['capabilities']['inspect'], False)
        self.assertEqual(agy['lastContext']['tokens'], 42000)
        self.assertEqual(agy['lastContext']['window'], 1048576)

        cc = by_exec[CC_EXEC]
        self.assertEqual(cc['capabilities']['nativeInput'], True)
        self.assertEqual(cc['capabilities']['controls'], True)

        # Lookup by executionId and by uuid fallback
        code, one = self.req('GET', '/api/claude/sessions?executionId=' + AGY_EXEC)
        self.assertEqual(code, 200, one)
        self.assertEqual([r['executionId'] for r in one['sessions']], [AGY_EXEC])
        code, by_uid = self.req('GET', '/api/claude/sessions?uuid=' + AGY_UUID)
        self.assertEqual(code, 200, by_uid)
        self.assertEqual([r['executionId'] for r in by_uid['sessions']], [AGY_EXEC])

        # Incremental antigravity change updates follower without breaking Claude rows
        self.host.agy[AGY_EXEC]['busy'] = True
        self.host.bump_agy(AGY_EXEC)
        self.follow()
        code, refreshed = self.req('GET', '/api/claude/sessions?executionId=' + AGY_EXEC)
        self.assertEqual(code, 200)
        self.assertEqual(refreshed['sessions'][0]['liveState']['phase'], 'running')

    def test_events_projection_binding_stars_round_reads_and_no_wake(self):
        row, page = self.open_agy_page()
        self.assertEqual(page['backend'], 'antigravity')
        self.assertEqual(page['executionId'], AGY_EXEC)
        self.assertEqual(page['source'], 'host')
        self.assertRegex(page['fileEpoch'], r'^[A-Za-z0-9_-]{1,256}$')
        self.assertEqual(page['subagents'], [])
        self.assertEqual(page['contextReadout']['state'], 'measured')
        self.assertEqual(page['contextReadout']['occupancy_tokens'], 42000)
        self.assertEqual(page['contextReadout']['window_tokens'], 1048576)
        self.assertEqual(page['targetInfo']['backend'], 'antigravity')
        self.assertEqual(page['targetInfo']['capabilities']['controls'], False)
        self.assertEqual(page['targetInfo']['capabilities']['nativeInput'], True)

        events = page['events']
        self.assertEqual([e['seq'] for e in events], [0, 1, 2, 3, 4])
        self.assertEqual([e['semanticKind'] for e in events], ['user', 'meta', 'meta', 'meta', 'assistant'])
        self.assertEqual([e['isMeta'] for e in events], [False, True, True, True, False])
        for e in events:
            self.assertEqual(e['calls'], [])
        # Genuine prose rows receive permanent item:antigravity:agy-<uuid>@<row_uuid> star keys; meta rows do not
        self.assertEqual(events[0]['star']['key'], f'item:antigravity:{AGY_EXEC}@{events[0]["uuid"]}')
        self.assertEqual(events[4]['star']['key'], f'item:antigravity:{AGY_EXEC}@{events[4]["uuid"]}')
        for meta_ev in events[1:4]:
            self.assertNotIn('star', meta_ev)

        # Delta append observes newly committed row cleanly
        new_row = {
            'seq': 5, 'uuid': str(uuidlib.uuid5(uuidlib.UUID(AGY_UUID), json.dumps([NATIVE_SID, 5]))),
            'kind': 'assistant', 'scope': 'main', 'status': 'ok', 'text': 'Follow-up note.',
            'textBytes': 15, 'time': '2026-12-06T03:00:09Z', 'generation': 1,
            'native_session_id': NATIVE_SID, 'step_index': 5,
            'native_type': 'PLANNER_RESPONSE', 'native_source': 'MODEL',
            'native_status': 'DONE', 'model': 'gemini-4-neon-xhigh', 'isMeta': False, 'partial': False, 'calls': [],
        }
        self.host.rows[AGY_EXEC].append(new_row)
        q_delta = urlencode({'sessionRef': page['sessionRef'], 'scopeRef': page['scopeRef'], 'cursor': page['deltaCursor']})
        code, delta = self.req('GET', '/api/claude/events?' + q_delta)
        self.assertEqual(code, 200, delta)
        self.assertEqual(delta['change'], 'append')
        self.assertEqual([e['seq'] for e in delta['events']], [5])

        # Conversation binding resolves stored Antigravity session without waking
        sk = f'antigravity:{AGY_EXEC}'
        code, bound = self.req('GET', '/api/conversation/binding?' + urlencode({'projection': 'host', 'sessionKey': sk}))
        self.assertEqual(code, 200, bound)
        self.assertEqual(bound['outcome'], 'ok')
        self.assertEqual(bound['binding']['backend'], 'antigravity')
        self.assertEqual(bound['binding']['executionId'], AGY_EXEC)

        # Item star capture & resolve + round reads on antigravity:agy-<uuid>
        star_key = events[4]['star']['key']
        star_ref = events[4]['star']['ref']
        code, starred = self.req('POST', '/api/item-stars', {
            'schemaVersion': 1,
            'key': star_key,
            'ref': star_ref,
            'starred': True,
        })
        self.assertEqual(code, 200, starred)
        self.assertEqual(starred['entry']['backend'], 'antigravity')
        code, resolved = self.req('GET', '/api/item-stars/resolve?' + urlencode({
            'key': star_key,
            'reader': json.dumps({'backend': 'antigravity', 'address': [page['sessionRef'], page['scopeRef']]}),
        }))
        self.assertEqual(code, 200, resolved)
        self.assertEqual(resolved['available'], True)
        self.assertEqual(resolved['seq'], 4)

        code, rr = self.req('POST', '/api/marks/round-reads', {
            'schemaVersion': 1, 'session': sk, 'set': {star_key: True},
        })
        self.assertEqual(code, 200, rr)
        code, rr_get = self.req('GET', '/api/marks/round-reads?' + urlencode({'session': sk}))
        self.assertEqual(code, 200, rr_get)
        self.assertIn(star_key, rr_get['reads'])

        # Browsing an ended Neon Manager NEVER calls resume or launch
        self.host.agy[AGY_EXEC].update(owner='gone', state='exited', ready=False, phase='ended', busy=False)
        self.host.bump_agy(AGY_EXEC)
        self.follow()
        before_calls = len(self.host.calls)
        code, ended_page = self.req('GET', '/api/claude/events?' + urlencode({
            'sessionRef': page['sessionRef'], 'scopeRef': page['scopeRef']}))
        self.assertEqual(code, 200, ended_page)
        self.assertEqual(ended_page['targetInfo']['lifecycle'], 'ended')
        self.assertEqual(ended_page['targetInfo']['capabilities']['reconnect'], True)
        self.assertEqual(ended_page['targetInfo']['capabilities']['nativeInput'], False)
        after_ops = [p.get('operation') for m, p in self.host.calls[before_calls:] if m == 'antigravity']
        self.assertNotIn('resume', after_ops)
        self.assertNotIn('launch', after_ops)

    def test_refine_context_genuine_prose_only_and_frozen_leaf_pin(self):
        _, page = self.open_agy_page()
        q = urlencode({
            'targetRef': page['targetRef'],
            'targetRevision': 1,
            'historyMode': 'budgeted',
        })
        code, ctx = self.req('GET', '/api/claude/context?' + q)
        self.assertEqual(code, 200, ctx)
        self.assertEqual(ctx['backend'], 'antigravity')
        self.assertIn('Hello Neon Manager, inspect the queue.', ctx['text'])
        self.assertIn('Queue checked: two programs are active and healthy.', ctx['text'])
        for forbidden in ('BEGIN TOOL RESULT DATA', 'internal tool payload', 'tool observation raw stdout', 'unknown native event record'):
            self.assertNotIn(forbidden, ctx['text'])
        self.assertEqual(ctx['users'], 1)

        # Frozen leafRef + fileEpoch pin revalidates cleanly on /api/claude/events
        code, pinned = self.req('GET', '/api/claude/events?' + urlencode({
            'targetRef': page['targetRef'],
            'leafRef': ctx['leafRef'], 'fileEpoch': ctx['fileEpoch'],
        }))
        self.assertEqual(code, 200, pinned)
        self.assertEqual(pinned['fileEpoch'], ctx['fileEpoch'])

    def test_idle_send_receipt_reconciliation_busy_and_controls_refusal(self):
        _, page = self.open_agy_page()
        t = page['targetInfo']
        mid1 = str(uuidlib.uuid4())
        send_body = {
            'schemaVersion': 1, 'backend': 'antigravity', 'targetRef': t['targetRef'],
            'executionId': t['executionId'], 'generation': t['generation'],
            'messageUuid': mid1, 'original': '  Check program status.  ', 'submitted': 'Check program status.',
        }
        code, sent = self.req('POST', '/api/claude/send', send_body)
        self.assertEqual(code, 200, sent)
        self.assertEqual(sent['backend'], 'antigravity')
        self.assertEqual(sent['receipt']['durable'], True)
        self.assertEqual(sent['receipt']['accepted'], True)
        self.assertEqual(sent['receipt']['consumed'], False)
        self.assertEqual(sent['receipt']['acknowledged'], False)
        send_calls = [p for m, p in self.host.calls if m == 'antigravity' and p.get('operation') == 'send']
        self.assertEqual(len(send_calls), 1)
        self.assertEqual(send_calls[0]['only_if_idle'], True)

        # Assistant row without native USER_INPUT consumption NEVER acknowledges input
        self.host.receipts[(AGY_EXEC, mid1)].update(responded=True, consumed=False, status='responded')
        rq = urlencode({'targetRef': t['targetRef'], 'executionId': t['executionId'], 'generation': t['generation'], 'messageUuid': mid1})
        code, rec = self.req('GET', '/api/claude/receipt?' + rq)
        self.assertEqual(code, 200, rec)
        self.assertEqual(rec['receipt']['responded'], True)
        self.assertEqual(rec['receipt']['consumed'], False)
        self.assertEqual(rec['receipt']['acknowledged'], False)

        # consumption_unknown marks uncertain and never acknowledges
        self.host.receipts[(AGY_EXEC, mid1)].update(status='consumption_unknown', consumed=False)
        code, unk = self.req('GET', '/api/claude/receipt?' + rq)
        self.assertEqual(code, 200, unk)
        self.assertEqual(unk['receipt']['acknowledged'], False)
        self.assertEqual(unk['receipt']['uncertain'], True)

        # Native USER_INPUT consumption reconciles to acknowledged=True
        self.host.receipts[(AGY_EXEC, mid1)].update(status='consumed', consumed=True)
        code, acked = self.req('GET', '/api/claude/receipt?' + rq)
        self.assertEqual(code, 200, acked)
        self.assertEqual(acked['receipt']['consumed'], True)
        self.assertEqual(acked['receipt']['acknowledged'], True)
        self.assertEqual(acked['receipt']['durable'], True)

        # Duplicate send with same messageUuid returns durable receipt without resending
        code, dup = self.req('POST', '/api/claude/send', send_body)
        self.assertEqual(code, 200, dup)
        self.assertEqual(dup['receipt']['acknowledged'], True)
        self.assertEqual(len([p for m, p in self.host.calls if m == 'antigravity' and p.get('operation') == 'send']), 1)

        # Same messageUuid with different words refuses 409
        code, mismatch = self.req('POST', '/api/claude/send', {**send_body, 'submitted': 'Different words'})
        self.assertEqual(code, 409, mismatch)

        # Steer refuses 409
        code, steered = self.req('POST', '/api/claude/send', {**send_body, 'messageUuid': str(uuidlib.uuid4()), 'steer': True})
        self.assertEqual(code, 409, steered)

        # Busy Send returns typed 409 errorCode='send_busy'
        self.host.agy[AGY_EXEC]['busy'] = True
        code, busy_err = self.req('POST', '/api/claude/send', {
            **send_body, 'messageUuid': str(uuidlib.uuid4()), 'original': 'Second msg', 'submitted': 'Second msg',
        })
        self.assertEqual(code, 409, busy_err)
        self.assertEqual(busy_err['status'], 'refused')
        self.assertEqual(busy_err['errorCode'], 'send_busy')

        # Runtime controls refuse 409 while idle Send stays available once idle
        code, ctrl_err = self.req('POST', '/api/claude/control', {
            'schemaVersion': 1, 'backend': 'antigravity', 'targetRef': t['targetRef'],
            'executionId': t['executionId'], 'generation': t['generation'],
            'requestId': str(uuidlib.uuid4()), 'operation': 'interrupt',
        })
        self.assertEqual(code, 409, ctrl_err)
        self.host.agy[AGY_EXEC]['busy'] = False
        code, idle_ok = self.req('POST', '/api/claude/send', {
            **send_body, 'messageUuid': str(uuidlib.uuid4()), 'original': 'Idle again', 'submitted': 'Idle again',
        })
        self.assertEqual(code, 200, idle_ok)
        self.assertEqual(idle_ok['receipt']['durable'], True)

    def test_explicit_reconnect_resume_generation_and_old_receipt_reachability(self):
        # Record a generation-1 durable receipt first
        _, page1 = self.open_agy_page()
        t1 = page1['targetInfo']
        mid1 = str(uuidlib.uuid4())
        code, _ = self.req('POST', '/api/claude/send', {
            'schemaVersion': 1, 'backend': 'antigravity', 'targetRef': t1['targetRef'],
            'executionId': t1['executionId'], 'generation': 1,
            'messageUuid': mid1, 'original': 'Gen1 work', 'submitted': 'Gen1 work',
        })
        self.assertEqual(code, 200)
        self.host.receipts[(AGY_EXEC, mid1)].update(consumed=True, status='consumed')

        # End generation 1 with proved-gone owner and native_session_id
        self.host.agy[AGY_EXEC].update(owner='gone', state='exited', ready=False, phase='ended', busy=False)
        self.host.bump_agy(AGY_EXEC)
        self.follow()
        _, ended_page = self.open_agy_page()
        t_end = ended_page['targetInfo']
        self.assertEqual(t_end['lifecycle'], 'ended')
        self.assertEqual(t_end['capabilities']['reconnect'], True)

        # Explicit reconnect calls Host resume once and mints generation 2 + fresh targetRef
        code, rec = self.req('POST', '/api/claude/reconnect', {
            'schemaVersion': 1, 'backend': 'antigravity', 'targetRef': t_end['targetRef'],
            'executionId': AGY_EXEC, 'generation': 1,
        })
        self.assertEqual(code, 200, rec)
        self.assertEqual(rec['backend'], 'antigravity')
        self.assertEqual(rec['previousGeneration'], 1)
        self.assertEqual(rec['generation'], 2)
        self.assertEqual(rec['role'], 'Manager')
        self.assertNotEqual(rec['targetRef'], t_end['targetRef'])
        self.assertEqual(rec['capabilities']['nativeInput'], True)
        self.assertEqual(rec['capabilities']['controls'], False)
        resume_calls = [p for m, p in self.host.calls if m == 'antigravity' and p.get('operation') == 'resume']
        self.assertEqual(len(resume_calls), 1)
        self.assertEqual(resume_calls[0], {'operation': 'resume', 'execution_id': AGY_EXEC})

        # Second reconnect while live reuses generation 2 idempotently (no second resume)
        self.follow()
        code, rec2 = self.req('POST', '/api/claude/reconnect', {
            'schemaVersion': 1, 'backend': 'antigravity', 'targetRef': rec['targetRef'],
            'executionId': AGY_EXEC, 'generation': 2,
        })
        self.assertEqual(code, 200, rec2)
        self.assertEqual(rec2['generation'], 2)
        self.assertEqual(len([p for m, p in self.host.calls if m == 'antigravity' and p.get('operation') == 'resume']), 1)

        # Old generation-1 receipt remains reachable even after generation 2 is live
        old_rq = urlencode({'targetRef': rec['targetRef'], 'executionId': AGY_EXEC, 'generation': 1, 'messageUuid': mid1})
        code, old_receipt = self.req('GET', '/api/claude/receipt?' + old_rq)
        self.assertEqual(code, 200, old_receipt)
        self.assertEqual(old_receipt['receipt']['generation'], 1)
        self.assertEqual(old_receipt['receipt']['message_uuid'], mid1)
        self.assertEqual(old_receipt['receipt']['acknowledged'], True)

        # Unproved owner ('unknown') refuses reconnect
        self.host.agy[AGY_EXEC].update(owner='unknown', state='ownership_unknown', ready=False, phase='attention')
        self.host.bump_agy(AGY_EXEC)
        self.follow()
        code, blocked = self.req('POST', '/api/claude/reconnect', {
            'schemaVersion': 1, 'backend': 'antigravity', 'targetRef': rec['targetRef'],
            'executionId': AGY_EXEC, 'generation': 2,
        })
        self.assertEqual(code, 409, blocked)


if __name__ == '__main__':
    unittest.main()
